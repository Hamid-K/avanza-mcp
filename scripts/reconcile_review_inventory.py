"""Read-only reconciliation of decoded native snapshots. No broker, clock or filesystem access."""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation


SOURCES = ('portfolio', 'ongoing', 'raw_orders', 'transactions', 'audit')
ZERO = Decimal(0)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(value):
    require(isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip()
            and str(value).lower() not in ('none', 'null'), 'missing identity')
    return str(value)


def number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f'not a quantity: {value!r}') from exc
    require(result.is_finite(), 'non-finite quantity')
    return result


def quantity(value):
    result = number(value)
    require(result >= 0, 'negative quantity')
    return result


def exact(value):
    if value is None:
        return None
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def day(value):
    return date.fromisoformat(str(value)[:10]).isoformat()


def rows(obj, key):
    value = obj.get(key)
    require(isinstance(value, list) and all(isinstance(r, dict) for r in value), f'incomplete {key}')
    return value


def unique(index, key, value):
    require(key not in index, f'duplicate {key!r}')
    index[key] = value


def bindings(row, tenant, account, *, required=True):
    account_values = [row[k] for k in ('account_id', 'Account ID', 'accountId') if k in row]
    if isinstance(row.get('account'), dict):
        account_values.append(row['account'].get('id'))
    require(not required or account_values, 'missing account binding')
    require(all(identity(v) == account for v in account_values), 'account mismatch')
    for field in ('tenant_session_id', 'tenant'):
        if field in row:
            require(row[field] == tenant, 'tenant mismatch')


def book_id(row):
    ids = [row[k] for k in ('orderbook_id', 'order_book_id', 'Order Book ID', 'orderbookId', 'orderBookId') if k in row]
    if isinstance(row.get('orderbook'), dict):
        ids.append(row['orderbook'].get('id'))
    require(ids and len({identity(v) for v in ids}) == 1, 'missing or conflicting book identity')
    return identity(ids[0])


def master_index(master):
    index = {}
    for instrument in rows(master, 'instruments'):
        for item in rows(instrument, 'accounts'):
            key = identity(item.get('tenant_session_id')), identity(item.get('account_id')), book_id(item)
            if 'orderbook_ids' in instrument:
                require(key[2] in {identity(v) for v in instrument['orderbook_ids']}, 'master book binding mismatch')
            exposure = (item.get('semantic_plan') or {}).get('intended_exposure')
            if exposure:
                bindings(exposure, *key[:2])
                require(book_id(exposure) == key[2] and quantity(exposure['current_holding']) == quantity(item['holding']),
                        'contradictory master exposure')
            unique(index, key, (instrument.get('instrument'), quantity(item['holding'])))
    return index


def path_sales(path):
    """Keep the published accounting and economic sets distinct, including unresolved identities."""
    index, lot_ids, accounting, economic = {}, set(), set(), set()
    declared = None
    if 'scope' in path:
        declared = {(identity(r['tenant_session_id']), identity(r['account_id']))
                    for r in rows(path['scope'], 'tenant_accounts')}
    for lot in rows(path, 'lots'):
        tenant, account = identity(lot.get('tenant_session_id')), identity(lot.get('account_id'))
        require(declared is None or (tenant, account) in declared, 'lot outside published scope')
        sid, lid = identity(lot.get('sale_transaction_id')), identity(lot.get('sale_lot_id'))
        require(lid not in lot_ids, 'duplicate path lot')
        lot_ids.add(lid)
        sold = quantity(lot['normalized_sold_quantity_exact'])
        filled = quantity(lot['qualifying_filled_quantity_exact'])
        unrestored = quantity(lot['economic_unrestored_quantity_exact'])
        unreserved = quantity(lot['accounting_unreserved_quantity_exact'])
        reservation = quantity(lot['active_unfilled_reservation_quantity_exact'])
        require(sold > 0 and sold == filled + unrestored and unrestored == unreserved + reservation,
                'published path quantities do not reconcile')
        require(lot['economically_unrestored_path'] is (unrestored > 0) and
                lot['accounting_open_path'] is (unreserved > 0), 'published open flags contradict quantities')
        if unrestored:
            economic.add(lid)
        if unreserved:
            accounting.add(lid)
        record = {
            'tenant': tenant, 'account': account, 'book': None if lot['orderbook_id'] is None else book_id(lot),
            'instrument': lot.get('instrument'), 'source_id': sid, 'date': day(lot['sale_timestamp']),
            'sold': exact(sold), 'sources': ['path'], 'lot_id': lid, 'published_fill_credit': exact(filled),
            'published_accounting_open': lot['accounting_open_path'],
            'published_economically_unrestored': lot['economically_unrestored_path'],
            'published_unreserved': exact(unreserved), 'published_reservation': exact(reservation),
            'published_blockers': lot.get('blocker_codes', []),
        }
        unique(index, (tenant, account, sid), record)
    for field, expected in [('current_accounting_open_lot_ids', accounting),
                            ('current_economically_unrestored_lot_ids', economic)]:
        ids = path.get(field)
        require(isinstance(ids, list) and len(ids) == len(expected) and set(ids) == expected,
                f'published {field} mismatch')
    return index


def transactions(payload, tenant, account, window):
    raw_scope = payload['raw_scope']
    bindings(raw_scope, tenant, account)
    require(raw_scope.get('exact_account_scope') is True, 'transaction scope not exact')
    start, end = day(payload['transactions_from']), day(payload['transactions_to'])
    require(start <= end and (not window or [start, end] == list(window)), 'transaction window mismatch')
    native = rows(payload['raw_payload'], 'transactions')
    require(len(native) == raw_scope.get('returned_rows'), 'raw transaction count mismatch')
    complete = (payload.get('truncation_risk') is False and raw_scope.get('unidentified_rows_filtered') == 0
                and raw_scope.get('unparseable_date_rows_filtered') == 0
                and {'BUY', 'SELL'}.issubset(payload.get('types', ())))
    ids, trades, exceptions = {}, {}, []
    for tx in native:
        bindings(tx, tenant, account)
        side = tx.get('type')
        if side not in ('BUY', 'SELL'):
            continue
        when = day(tx.get('tradeDate') or tx.get('date'))
        require(start <= when <= end, 'transaction outside captured window')
        sid = tx.get('id')
        if sid:
            sid = identity(sid)
            if sid in ids:
                require(ids[sid] == tx, f'conflicting transaction {sid}')
                continue
            ids[sid] = tx
        if (not sid or tx.get('cancelled') is not False or tx.get('cancelDate') or tx.get('intraday') is not False):
            exceptions.append({'source_id': sid, 'date': when, 'side': side, 'reason': 'identity_or_booking_unconfirmed'})
            continue
        value = number(tx['volume']['value'])
        require(value < 0 if side == 'SELL' else value > 0, 'trade sign mismatch')
        book = (tx.get('orderbook') or {}).get('id')
        trades[sid] = (side, identity(book) if book is not None else None, when, abs(value), tx.get('instrumentName'))
    return trades, exceptions, complete, [start, end]


def reconcile_sales(scope, tenant, account, sales, path_date):
    trades, exceptions, complete, window = {}, [], False, None
    if scope.get('transactions') is not None:
        trades, exceptions, complete, window = transactions(scope['transactions'], tenant, account, scope.get('window'))
    for sid, (side, book, when, amount, name) in trades.items():
        if sid in sales:
            old = sales[sid]
            require(side == 'SELL' and (book, when, exact(amount)) == (old['book'], old['date'], old['sold']),
                    'native trade contradicts path identity or economics')
            old['sources'].append('transactions')
        elif side == 'SELL':
            sales[sid] = {'tenant': tenant, 'account': account, 'book': book, 'instrument': name,
                          'source_id': sid, 'date': when, 'sold': exact(amount), 'sources': ['transactions'],
                          'lot_id': None, 'published_fill_credit': '0'}

    used, credited, allocations = Counter(), Counter(), defaultdict(list)
    links = set()
    for item in scope.get('allocations', ()):
        bindings(item, tenant, account, required=False)
        sid, fid, evidence = (identity(item[k]) for k in ('sale_id', 'fill_id', 'source_id'))
        require(complete and not exceptions, 'allocation needs complete, unambiguous booking evidence')
        sale, fill = sales.get(sid), trades.get(fid)
        require(sale and fill and fill[0] == 'BUY' and fill[1] and fill[1] == sale['book'], 'unmatched fill')
        require(fill[2] > sale['date'] and (not path_date or fill[2] > path_date), 'fill not provably later or already in publication window')
        require((sid, fid) not in links, 'duplicate allocation')
        links.add((sid, fid))
        amount = quantity(item['quantity'])
        used[fid] += amount
        credited[sid] += amount
        require(amount > 0 and used[fid] <= fill[3] and
                credited[sid] <= quantity(sale['sold']) - quantity(sale['published_fill_credit']), 'overallocated fill or sale')
        allocations[sid].append({'fill_id': fid, 'date': fill[2], 'quantity': exact(amount), 'source_id': evidence})

    dispositions = {}
    for item in scope.get('dispositions', ()):
        bindings(item, tenant, account, required=False)
        sid = identity(item['sale_id'])
        require(sid in sales and day(item['date']) >= sales[sid]['date'], 'unmatched or premature disposition')
        unique(dispositions, sid, {'decision': identity(item['decision']), 'source_id': identity(item['source_id']),
                                   'date': day(item['date'])})
    for sid, sale in sales.items():
        remaining = quantity(sale['sold']) - quantity(sale['published_fill_credit']) - credited[sid]
        sale.update(new_fill_allocations=allocations.get(sid, []), new_fill_credit=exact(credited[sid]),
                    order_execution_credit='0', economically_unrestored=exact(remaining),
                    disposition=dispositions.get(sid), disposition_status='documented' if sid in dispositions else 'not_evidenced')
    return {'transaction_window': window, 'transaction_window_complete': complete, 'nonbooked_or_unidentified': exceptions}


def native_order_groups(payload, tenant, account):
    """Project native open buckets, never cancelled history, checking parent/child identity."""
    require(isinstance(payload, dict), 'missing raw order envelope')
    groups = [(None, payload)]
    if 'accounts' in payload:
        for group in rows(payload, 'accounts'):
            owner = identity(group.get('id') or group.get('accountId') or group.get('account_id'))
            bindings(group, tenant, owner, required=False)
            groups.append((owner, group))
    regular, funds = [], []
    recognized = set()
    for parent, group in groups:
        require(not group.get('error') and not group.get('errors'), 'failed raw order read')
        for bucket in ('orders', 'openOrders', 'items', 'buyOrders', 'sellOrders', 'fundOrders', 'fund_orders'):
            if bucket not in group:
                continue
            is_fund = bucket in ('fundOrders', 'fund_orders')
            if parent in (None, account):
                recognized.add('fund' if is_fund else 'regular')
            for item in rows(group, bucket):
                owner = identity(parent or item.get('accountId') or item.get('account_id') or
                                 (item.get('account') or {}).get('id'))
                bindings(item, tenant, owner, required=parent is None)
                if owner != account:
                    continue
                row = {**item, 'account_id': owner}
                if bucket in ('buyOrders', 'sellOrders'):
                    row.setdefault('side', 'BUY' if bucket == 'buyOrders' else 'SELL')
                (funds if is_fund else regular).append(row)
    require(recognized == {'regular', 'fund'}, 'raw regular/fund order coverage unavailable')
    return regular, funds


def order_rows(scope, tenant, account):
    ongoing, raw = scope.get('ongoing'), scope.get('raw_orders')
    orders = {}

    def extract(items, kind):
        result = {}
        for row in items:
            bindings(row, tenant, account)
            book = book_id(row)
            if kind == 'conditional' and row.get('status') != 'ACTIVE':
                require(row.get('status') in ('CANCELLED', 'CANCELED', 'EXPIRED', 'TRIGGERED', 'FAILED',
                                              'DELETED', 'REJECTED', 'FILLED'), 'unresolved conditional order status')
                continue
            oid = identity(row.get('stop_loss_id') if kind == 'conditional' else row.get('order_id') or row.get('orderId') or row.get('id'))
            side = row.get('side') or row.get('Side') or row.get('orderType') or row.get('fundOrderType') or row.get('type')
            require(side in ('BUY', 'SELL'), 'unknown order side')
            volume = row.get('volume', row.get('Volume'))
            if isinstance(volume, dict):
                volume = volume.get('value')
            remaining = volume if kind == 'conditional' else row.get('remaining_volume', row.get('remainingVolume'))
            if isinstance(remaining, dict):
                remaining = remaining.get('value')
            # Fund amounts may be money, not shares; never subtract them from units.
            amount = None if remaining is None or kind == 'fund' else quantity(remaining)
            if amount is not None and volume is not None:
                require(amount <= quantity(volume), 'remaining quantity exceeds order')
            unique(result, (kind, oid), {'kind': kind, 'source_id': oid, 'book': book, 'side': side,
                   'volume': exact(quantity(volume)) if volume is not None else None, 'remaining': exact(amount),
                   'valid_until': row.get('valid_until') or row.get('Valid Until') or row.get('validUntil'), 'execution_credit': '0'})
        return result

    def crosscheck(primary, other):
        require(primary.keys() == other.keys(), 'order identities differ across sources')
        for key, order in primary.items():
            for field in ('book', 'side', 'volume', 'remaining', 'valid_until'):
                previous = other[key][field]
                if order[field] is None:
                    order[field] = previous
                elif previous is not None:
                    require(order[field] == previous, 'conflicting order terms')

    displayed = None
    if ongoing is not None:
        orders.update(extract(rows(ongoing, 'stoplosses'), 'conditional'))
        displayed = extract(rows(ongoing, 'open_orders'), 'regular')
        orders.update(displayed)
    if raw is not None:
        native_regular, native_funds = native_order_groups(raw.get('raw'), tenant, account)
        regular = extract(rows(raw, 'orders'), 'regular')
        crosscheck(regular, extract(native_regular, 'regular'))
        if displayed is not None:
            crosscheck(regular, displayed)
        orders.update(regular)
        funds = rows(raw, 'fund_orders')
        require(raw.get('fund_order_count') == len(funds), 'fund order count mismatch')
        projected = extract(funds, 'fund')
        crosscheck(projected, extract(native_funds, 'fund'))
        orders.update(projected)
    return list(orders.values())


def position_target(plan, status, supplied):
    if supplied is not None:
        kind = supplied['status']
        require(kind in ('desired', 'known_marker', 'missing', 'unverified'), 'unsupported target status')
        result = {'status': kind, 'source_id': identity(supplied['source_id']), 'quantity': None}
        if supplied.get('quantity') is not None:
            require(kind == 'desired', 'only a verified desired target may carry a quantity')
            result['quantity'] = exact(quantity(supplied['quantity']))
        return result
    marker = (plan.get('protection_classification') == 'MARKER_EXCEPTION'
              or plan.get('bucket') in ('MARKER', 'TARGET_UNSET_MARKER_REVIEW')
              or (plan.get('strategy_class') or '').split('_')[-1] == 'MARKER')
    kind = ('known_marker' if marker and status == 'RECORDED' else 'unverified') if plan else 'missing'
    return {'status': kind, 'quantity': None, 'source_id': 'audit.position_strategy' if plan else None}


def scoped_inventory(scope, tenant, account, history, sales, threshold):
    portfolio, audit = scope.get('portfolio'), scope.get('audit')
    positions, plans, values, names = {}, {}, {}, {}
    if portfolio is not None:
        for item in rows(portfolio, 'positions'):
            bindings(item, tenant, account)
            book = book_id(item)
            unique(positions, book, quantity(item['volume']))
            names[book] = item.get('stock') or item.get('Stock')
            amount = str(item.get('Value') or '').split()
            values[book] = number(amount[0]) if len(amount) == 2 and amount[1] == 'SEK' else None
    orders = defaultdict(list)
    for order in order_rows(scope, tenant, account):
        orders[order['book']].append(order)
    audit_sources = {}
    if audit is not None:
        require(audit.get('tenant_session_id') == tenant and audit.get('audit_scope') == 'ACCOUNT', 'audit not tenant/account scoped')
        block = audit['position_strategy']
        bindings(block, tenant, account)
        for item in rows(block, 'positions'):
            bindings(item, tenant, account)
            book = book_id(item)
            unique(plans, book, item)
        audit_sources = audit.get('sources', {})
        if portfolio is not None and audit_sources.get('portfolio', {}).get('available') is True:
            require({b: q for b, q in positions.items() if q} ==
                    {b: quantity(p['holding']) for b, p in plans.items() if quantity(p['holding'])}, 'audit holding crosscheck failed')
    lot_ids = defaultdict(list)
    for sid, sale in sales.items():
        if sale['book'] is not None:
            lot_ids[sale['book']].append(sid)
    targets = scope.get('targets', {})
    for book, target in targets.items():
        bindings(target, tenant, account, required=False)
        require(target.get('orderbook_id', book) == book, 'target book mismatch')
    keys = set(positions) | set(orders) | set(plans) | set(history) | set(lot_ids) | set(targets)
    output = []
    for book in sorted(keys):
        held = positions.get(book, ZERO) if portfolio is not None else None
        plan_row = plans.get(book, {})
        plan = plan_row.get('position_strategy') or {}
        campaign = plan.get('campaign') or {}
        floor = quantity(campaign['frozen_core_floor_antal']) if campaign.get('frozen_core_floor_antal') is not None else None
        live_orders = orders.get(book, [])
        sells = [r for r in live_orders if r['side'] == 'SELL']
        complete = scope.get('ongoing') is not None and scope.get('raw_orders') is not None
        if audit is not None:
            complete = complete and all(audit_sources.get(k, {}).get('available') is True for k in ('stoplosses', 'open_orders'))
            complete = complete and audit.get('order_error_count') == 0 and audit.get('stop_error_count') == 0
        if plan_row and scope.get('ongoing') is not None and audit_sources.get('stoplosses', {}).get('available') is True:
            actual = {r['source_id']: quantity(r['remaining']) for r in sells if r['kind'] == 'conditional'}
            audited = {}
            for r in rows(plan_row, 'active_sell_rows'):
                unique(audited, identity(r.get('stop_loss_id')), quantity(r['antal']))
            require(actual == audited, 'audit conditional SELL crosscheck failed')
        visible_sell = sum((quantity(r['remaining']) for r in sells), ZERO) if all(r['remaining'] is not None for r in sells) else None
        after = held - visible_sell if held is not None and complete and visible_sell is not None else None
        historical = history.get(book)
        if historical is not None:
            comparison = ('inaccessible' if held is None else 'historical_only' if not held else
                          'overlap_exact' if historical[1] == held else 'overlap_changed')
        else:
            comparison = 'missing_in_master' if held else 'not_held_in_either'
            if held is None:
                comparison = 'inaccessible'
        holding_status = ('inaccessible' if held is None else 'observed' if held else 'flat' if
                          book in positions or book in lot_ids or book in orders else 'absent')
        value = values.get(book)
        output.append({'tenant': tenant, 'account': account, 'book': book,
                       'instrument': names.get(book) or plan_row.get('stock') or (historical or [None])[0] or
                       next((sales[s]['instrument'] for s in lot_ids.get(book, ()) if sales[s]['instrument']), None),
                       'holding_status': holding_status, 'held': exact(held), 'value_sek': exact(value),
                       'small_stake_review': None if value is None or threshold is None else bool(held and value < threshold),
                       'plan_status': plan_row.get('position_strategy_status') or ('not_observed' if audit is not None else 'inaccessible'),
                       'plan_source': plan.get('source'), 'plan_as_of': plan.get('source_snapshot_at'),
                       'plan_recorded_held': (plan_row.get('recorded_live_state') or {}).get('holding'),
                       'recorded_retained_core': plan.get('retained_core_antal'),
                       'campaign_id': campaign.get('campaign_id'), 'frozen_floor': exact(floor),
                       'approved_baseline': campaign.get('approved_baseline_antal'),
                       'original_sale_allowance': campaign.get('cumulative_sale_allowance_antal'),
                       'protection_status': plan_row.get('position_protection_status'),
                       'recorded_sell_target': plan.get('protection_target_antal'),
                       'exposure_target': (position_target(plan, plan_row.get('position_strategy_status'), targets.get(book))
                                           if audit is not None or book in targets else
                                           {'status': 'unverified', 'source_id': None, 'quantity': None}),
                       'orders': live_orders, 'orders_complete': complete, 'visible_sell_remaining': exact(visible_sell),
                       'held_after_all_sells': exact(after), 'below_floor_now': None if held is None or floor is None else held < floor,
                       'below_floor_after_all_sells': None if after is None or floor is None else after < floor,
                       'sale_ids': sorted(lot_ids.get(book, ())), 'master_comparison': comparison,
                       'master_holding': exact(historical[1]) if historical is not None else None})
    return output


def reconcile(scopes, master, path_role, *, small_stake_sek=25000):
    """Return scoped rows, dated sales and the historical-master comparison (exact decimal strings).

    scopes[name]: tenant, account, optional purpose, and decoded native account-level results
    portfolio, ongoing, raw_orders, transactions, audit. Omit/use None for an unavailable
    source; an empty payload is not evidence of an empty account. Optional window=[from,to],
    policy_status=assigned|excluded|unverified (scope policy, independent of broker inventory).
    targets[book]={status,source_id[,quantity]} supplies externally evidenced exposure intent.
    allocations=[{sale_id,fill_id,quantity,source_id}] and dispositions=[{sale_id,date,
    decision,source_id}] are explicit evidence, never inferred from side/price/volume.
    The small-stake threshold is a review filter, not an exposure target. No implied authority.
    """
    historical = master_index(master)
    published = path_sales(path_role)
    path_date = day(path_role['generated_at']) if published else None
    scopes_out, all_rows, all_sales, unkeyed = {}, [], [], []
    by_scope, master_by_scope = defaultdict(dict), defaultdict(dict)
    for (tenant, account, book), item in historical.items():
        master_by_scope[tenant, account][book] = item
    for (tenant, account, sid), sale in published.items():
        by_scope[tenant, account][sid] = sale
    seen, master_counts = set(), Counter()
    threshold = quantity(small_stake_sek) if small_stake_sek is not None else None
    for name, scope in scopes.items():
        key = identity(scope['tenant']), identity(scope['account'])
        require(key not in seen, 'duplicate named scope')
        seen.add(key)
        policy = scope.get('policy_status', 'unverified')
        require(policy in ('unverified', 'assigned', 'excluded'), 'unsupported policy status')
        for source in SOURCES:
            if scope.get(source) is not None:
                bindings(scope[source], *key)
        sales = by_scope[key]
        tx_info = reconcile_sales(scope, *key, sales, path_date)
        items = scoped_inventory(scope, *key, master_by_scope.get(key, {}), sales, threshold)
        if key in master_by_scope:
            master_counts.update(r['master_comparison'] for r in items if r['master_comparison'] != 'not_held_in_either')
        all_rows.extend(items)
        for sale in sorted(sales.values(), key=lambda s: (s['date'], s['source_id'])):
            all_sales.append(sale)
            if sale['book'] is None:
                unkeyed.append({'tenant': key[0], 'account': key[1], 'source_id': sale['source_id']})
        available = scope.get('portfolio') is not None
        scopes_out[name] = {'tenant': key[0], 'account': key[1], 'purpose': scope.get('purpose'), 'policy_status': policy,
                            'portfolio_status': ('inaccessible' if not available else 'observed' if
                                                 any(r['holding_status'] == 'observed' for r in items) else 'flat'),
                            'source_available': {s: scope.get(s) is not None for s in SOURCES},
                            'audit_source_observations': (scope.get('audit') or {}).get('sources', {}),
                            'in_master_scope': key in master_by_scope, **tx_info}
    require((set(master_by_scope) | set(by_scope)) <= seen, 'missing named scope for path or master')
    return {'scopes': scopes_out, 'rows': all_rows, 'sales': all_sales, 'unkeyed_sales': unkeyed,
            'master_comparison': dict(master_counts), 'small_stake_threshold_sek': exact(threshold),
            'small_stake_review_dimensions': ['strategic_purpose', 'full_friction', 'missed_exposure'],
            'path_generated_at': path_role.get('generated_at')}

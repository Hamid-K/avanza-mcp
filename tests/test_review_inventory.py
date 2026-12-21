"""Synthetic, offline account- and booked-lot reconciliation."""

from copy import deepcopy
from itertools import permutations

import pytest

from scripts.reconcile_review_inventory import reconcile


def scope(account='acct', tenant='tenant'):
    return {'tenant': tenant, 'account': account, 'portfolio': {'account_id': account, 'positions': []},
            'ongoing': {'account_id': account, 'stoplosses': [], 'open_orders': [], 'paper_orders': []},
            'raw_orders': {'account_id': account, 'orders': [], 'fund_orders': [], 'fund_order_count': 0,
                           'raw': {'orders': [], 'cancelledOrders': [], 'fundOrders': []}},
            'transactions': {'account_id': account, 'transactions_from': '2020-03-01', 'transactions_to': '2020-03-31',
                             'types': ['BUY', 'SELL'], 'truncation_risk': False, 'raw_payload': {'transactions': []},
                             'raw_scope': {'account_id': account, 'exact_account_scope': True, 'returned_rows': 0,
                                           'unparseable_date_rows_filtered': 0, 'unidentified_rows_filtered': 0}},
            'audit': {'account_id': account, 'tenant_session_id': tenant, 'audit_scope': 'ACCOUNT',
                      'order_error_count': 0, 'stop_error_count': 0,
                      'sources': {k: {'available': True} for k in ('portfolio', 'open_orders', 'stoplosses')},
                      'position_strategy': {'account_id': account, 'positions': []}}}


def position(s, book, held, value='100 SEK', *, plan=None):
    s['portfolio']['positions'].append({'account_id': s['account'], 'orderbook_id': book, 'stock': book,
                                       'volume': held, 'Value': value})
    s['audit']['position_strategy']['positions'].append({
        'account_id': s['account'], 'orderbook_id': book, 'stock': book, 'holding': held,
        'active_sell_rows': [], 'position_strategy_status': 'MISSING' if plan is None else 'RECORDED',
        'position_strategy': plan})


def pending(s, book, sid, side, volume):
    s['ongoing']['stoplosses'].append({'account_id': s['account'], 'orderbook_id': book, 'stop_loss_id': sid,
                                      'status': 'ACTIVE', 'side': side, 'volume': volume})
    if side == 'SELL':
        for p in s['audit']['position_strategy']['positions']:
            if p['orderbook_id'] == book:
                p['active_sell_rows'].append({'stop_loss_id': sid, 'antal': volume})


def native(s, sid, book, when, units, **overrides):
    tx = {'account': {'id': s['account']}, 'orderbook': {'id': book}, 'id': sid, 'tradeDate': when,
          'type': 'BUY' if units > 0 else 'SELL', 'volume': {'value': units}, 'cancelled': False,
          'intraday': False, 'instrumentName': book, **overrides}
    s['transactions']['raw_payload']['transactions'].append(tx)
    s['transactions']['raw_scope']['returned_rows'] += 1
    return tx


def lot(book='archived', sid='historical', **changes):
    return {'tenant_session_id': 'tenant', 'account_id': 'acct', 'orderbook_id': book,
            'sale_transaction_id': sid, 'sale_lot_id': 'lot-' + sid, 'sale_timestamp': '2020-01-01',
            'instrument': 'legacy', 'normalized_sold_quantity_exact': '12', 'qualifying_filled_quantity_exact': '3',
            'economic_unrestored_quantity_exact': '9', 'accounting_unreserved_quantity_exact': '0',
            'active_unfilled_reservation_quantity_exact': '9', 'economically_unrestored_path': True,
            'accounting_open_path': False, **changes}


def path(*lots):
    return {'generated_at': '2020-02-01T00:00:00Z', 'lots': list(lots),
            'current_economically_unrestored_lot_ids': [r['sale_lot_id'] for r in lots if r['economically_unrestored_path']],
            'current_accounting_open_lot_ids': [r['sale_lot_id'] for r in lots if r['accounting_open_path']]}


def master(*pairs):
    return {'instruments': [{'instrument': book, 'accounts': [{'tenant_session_id': 'tenant', 'account_id': 'acct',
                                                               'orderbook_id': book, 'holding': held}]} for book, held in pairs]}


def run(s, historical=None, published=None):
    return reconcile({'example': s}, historical or master(), published or path())


def test_union_and_independent_sells_with_retained_floor_and_historical_only_key():
    s = scope()
    position(s, 'exact', '10.05', plan={'campaign': {'frozen_core_floor_antal': '5.1'}, 'protection_target_antal': 3})
    position(s, 'changed', 3, '25000 SEK', plan={'strategy_class': 'WATCH_MARKER'})
    position(s, 'new', 1)
    pending(s, 'exact', 's1', 'SELL', 3)
    pending(s, 'exact', 's2', 'SELL', 2)
    pending(s, 'order-only', 'b1', 'BUY', 8)
    s['ongoing']['paper_orders'].append({'order_id': 'paper', 'orderbook_id': 'paper-only'})
    s['targets'] = {'new': {'status': 'desired', 'quantity': '2.5', 'source_id': 'owner:example'}}
    result = run(s, master(('exact', '10.050'), ('changed', 4), ('gone', 7)), path(lot()))
    books = {r['book']: r for r in result['rows']}
    assert set(books) == {'exact', 'changed', 'new', 'gone', 'archived', 'order-only'}
    assert result['master_comparison'] == {'overlap_exact': 1, 'overlap_changed': 1, 'missing_in_master': 1, 'historical_only': 1}
    assert books['gone']['holding_status'] == 'absent'
    assert books['order-only']['holding_status'] == books['archived']['holding_status'] == 'flat'
    assert books['archived']['sale_ids'] == ['historical']
    assert books['exact']['below_floor_after_all_sells'] and not books['exact']['below_floor_now']
    assert books['exact']['held_after_all_sells'] == '5.05'
    assert books['exact']['small_stake_review'] and not books['changed']['small_stake_review']
    assert books['changed']['exposure_target']['status'] == 'known_marker'
    assert books['exact']['exposure_target']['quantity'] is None
    assert books['exact']['exposure_target']['status'] == 'unverified'
    assert books['new']['exposure_target']['quantity'] == '2.5'
    assert books['gone']['exposure_target']['status'] == 'missing'
    sale, = result['sales']
    assert sale['published_economically_unrestored'] and not sale['published_accounting_open']
    assert sale['economically_unrestored'] == sale['published_reservation'] == '9'
    assert sale['order_execution_credit'] == '0'


@pytest.mark.parametrize(('bucket', 'status', 'expected'), [
    ('TARGET_UNSET_MARKER_REVIEW', 'RECORDED', 'known_marker'),
    ('TARGET_UNSET_MARKER_REVIEW', 'STALE_MISMATCH', 'unverified'),
    ('INTENTIONAL_MARKER_OR_CORE_HOLD', 'RECORDED', 'unverified'),
])
def test_explicit_observation_marker_does_not_imply_a_desired_exposure(bucket, status, expected):
    s = scope()
    position(s, 'b', 1, plan={'bucket': bucket, 'strategy_class': 'GROWTH_CORE'})
    s['audit']['position_strategy']['positions'][0]['position_strategy_status'] = status
    row, = run(s)['rows']
    assert row['exposure_target']['status'] == expected
    assert row['exposure_target']['quantity'] is None


def test_reviewed_marker_exception_identifies_role_without_inventing_a_target():
    s = scope()
    position(s, 'b', 1, plan={'protection_classification': 'MARKER_EXCEPTION'})
    row, = run(s)['rows']
    assert row['exposure_target']['status'] == 'known_marker'
    assert row['exposure_target']['quantity'] is None


def test_account_scope_not_shared_by_login_or_by_account_number_alone():
    a, b, c = scope(), scope('other'), scope(tenant='elsewhere')
    position(a, 'same-book', 1)
    position(b, 'same-book', 2)
    position(c, 'same-book', 3)
    for s in (a, b, c):
        native(s, 'same-id', 'same-book', '2020-03-01', -1)
    b['purpose'] = 'separate_policy'
    out = reconcile({'one': a, 'two': b, 'three': c}, master(('same-book', 1)), path())
    assert {(r['tenant'], r['account'], r['held']) for r in out['rows']} == {
        ('tenant', 'acct', '1'), ('tenant', 'other', '2'), ('elsewhere', 'acct', '3')}
    assert len(out['sales']) == 3 and out['master_comparison'] == {'overlap_exact': 1}
    assert out['scopes']['two']['purpose'] == 'separate_policy'


def test_missing_source_is_not_flat_and_unkeyed_sales_never_join_by_instrument_name():
    s = scope()
    s['portfolio'] = None
    out = run(s, master(('archived', 4)), path(lot(), lot(None, 'unknown-a'), lot(None, 'unknown-b')))
    row, = out['rows']
    assert row['held'] is None and row['holding_status'] == row['master_comparison'] == 'inaccessible'
    assert row['sale_ids'] == ['historical']
    assert {r['source_id'] for r in out['unkeyed_sales']} == {'unknown-a', 'unknown-b'}
    assert out['scopes']['example']['portfolio_status'] == 'inaccessible'
    assert run(scope())['scopes']['example']['portfolio_status'] == 'flat'


def test_separate_native_partials_duplicate_id_and_split_allocations_are_order_independent():
    s = scope()
    original = native(s, 'exec-a', 'b', '2020-03-10', -4)
    native(s, 'exec-b', 'b', '2020-03-10', -4)
    native(s, 'buy', 'b', '2020-03-12', 3)
    pending(s, 'b', 'unfilled', 'BUY', 30)
    s['dispositions'] = [{'sale_id': 'exec-a', 'date': '2020-03-11', 'decision': 'no reentry', 'source_id': 'decision-a'}]
    s['allocations'] = [{'sale_id': 'exec-b', 'fill_id': 'buy', 'quantity': 2, 'source_id': 'allocation-review'}]
    for order in permutations(s['transactions']['raw_payload']['transactions']):
        trial = deepcopy(s)
        trial['transactions']['raw_payload']['transactions'] = [*order, original]
        trial['transactions']['raw_scope']['returned_rows'] = 4
        out = run(trial)
        a, b = out['sales']
        assert (a['source_id'], a['date'], a['disposition_status'], a['economically_unrestored']) == ('exec-a', '2020-03-10', 'documented', '4')
        assert (b['source_id'], b['date'], b['disposition_status'], b['economically_unrestored']) == ('exec-b', '2020-03-10', 'not_evidenced', '2')
        assert b['new_fill_allocations'][0]['fill_id'] == 'buy'
        assert a['new_fill_credit'] == b['order_execution_credit'] == '0'
    s['allocations'].append({'sale_id': 'exec-a', 'fill_id': 'buy', 'quantity': 2, 'source_id': 'allocation-review'})
    with pytest.raises(ValueError, match='overallocated'):
        run(s)


def test_path_native_overlap_preserves_a_single_sale_and_never_credits_an_unlinked_buy():
    s = scope()
    native(s, 'historical', 'b', '2020-03-01', -12)
    native(s, 'new-buy', 'b', '2020-03-08', 9)
    out = run(s, published=path(lot('b', sale_timestamp='2020-03-01')) | {'generated_at': '2020-03-02'})
    sale, = out['sales']
    assert sale['sources'] == ['path', 'transactions'] and sale['economically_unrestored'] == '9'
    assert sale['disposition_status'] == 'not_evidenced'


@pytest.mark.parametrize('bad', ['earlier', 'same-day', 'different-book', 'cancelled', 'intraday', 'truncated', 'missing-id'])
def test_no_inferred_credit_on_ambiguous_buy_evidence(bad):
    s = scope()
    native(s, 'sell', 'b', '2020-03-10', -5)
    native(s, None if bad == 'missing-id' else 'buy', 'z' if bad == 'different-book' else 'b',
           {'earlier': '2020-03-01', 'same-day': '2020-03-10'}.get(bad, '2020-03-11'), 2,
           cancelled=bad == 'cancelled', intraday=bad == 'intraday')
    s['transactions']['truncation_risk'] = bad == 'truncated'
    assert run(s)['sales'][0]['economically_unrestored'] == '5'
    s['allocations'] = [{'sale_id': 'sell', 'fill_id': 'buy', 'quantity': 1, 'source_id': 'review'}]
    with pytest.raises(ValueError):
        run(s)


@pytest.mark.parametrize('bad', ['top-account', 'row-account', 'audit-tenant', 'audit-quantity', 'order-id',
                                 'window', 'role-membership', 'duplicate-sale-id', 'foreign-master'])
def test_bad_bindings_and_crosschecks_do_not_publish(bad):
    s, p, m = scope(), path(lot()), master()
    position(s, 'b', 5)
    pending(s, 'b', 'conditional', 'SELL', 1)
    native(s, 'tx', 'b', '2020-03-02', -3)
    if bad == 'top-account':
        s['ongoing']['account_id'] = 'other'
    elif bad == 'row-account':
        s['transactions']['raw_payload']['transactions'][0]['account']['id'] = 'other'
    elif bad == 'audit-tenant':
        s['audit']['tenant_session_id'] = 'other'
    elif bad == 'audit-quantity':
        s['portfolio']['positions'][0]['volume'] = 4
    elif bad == 'order-id':
        s['audit']['position_strategy']['positions'][0]['active_sell_rows'][0]['stop_loss_id'] = 'replaced'
    elif bad == 'window':
        s['window'] = ['2020-03-05', '2020-03-31']
    elif bad == 'role-membership':
        p['current_accounting_open_lot_ids'] = ['lot-historical']
    elif bad == 'duplicate-sale-id':
        native(s, 'tx', 'b', '2020-03-02', -4)
    elif bad == 'foreign-master':
        m = master(('b', 1))
        m['instruments'][0]['accounts'][0]['account_id'] = 'foreign'
    with pytest.raises(ValueError):
        run(s, m, p)


def test_raw_regular_partial_is_one_independent_sell_not_two_and_not_a_cash_fill():
    s = scope()
    position(s, 'b', 15, plan={'campaign': {'frozen_core_floor_antal': 7}})
    pending(s, 'b', 'child', 'SELL', 2)
    raw = {'orderId': 'partial', 'accountId': 'acct', 'orderbook': {'id': 'b'}, 'type': 'SELL',
           'volume': {'value': 10}, 'remainingVolume': {'value': 6}}
    s['raw_orders']['raw']['orders'] = [raw]
    display = {'order_id': 'partial', 'account_id': 'acct', 'order_book_id': 'b', 'side': 'SELL', 'Volume': 10}
    s['raw_orders']['orders'] = [display]
    s['ongoing']['open_orders'] = [display]
    s['raw_orders']['raw']['fundOrders'] = [{'id': 'foreign', 'accountId': 'other'}]
    out, = run(s)['rows']
    assert len(out['orders']) == 2 and out['visible_sell_remaining'] == '8'
    assert out['held_after_all_sells'] == '7' and not out['below_floor_after_all_sells']
    s['raw_orders']['raw']['orders'] = []
    with pytest.raises(ValueError, match='identities differ'):
        run(s)


def test_scoped_fund_sale_without_proven_units_is_not_treated_as_zero_or_cash_quantity():
    s = scope()
    position(s, 'fund', '12.125')
    fund = {'id': 'fund-parent', 'accountId': 'acct', 'orderbook': {'id': 'fund'}, 'type': 'SELL',
            'remainingVolume': {'value': 300, 'unit': 'SEK'}}
    s['raw_orders']['raw']['fundOrders'] = [fund]
    s['raw_orders']['fund_orders'] = [fund]
    s['raw_orders']['fund_order_count'] = 1
    book, = run(s)['rows']
    assert book['visible_sell_remaining'] is None and book['held_after_all_sells'] is None
    assert book['orders'][0]['kind'] == 'fund' and book['orders'][0]['execution_credit'] == '0'


def test_unavailable_order_source_never_implies_all_sells_leave_the_floor_intact():
    s = scope()
    position(s, 'b', 7, plan={'campaign': {'frozen_core_floor_antal': 4}})
    s['raw_orders'] = None
    book, = run(s)['rows']
    assert not book['orders_complete']
    assert book['below_floor_after_all_sells'] is None and book['held_after_all_sells'] is None

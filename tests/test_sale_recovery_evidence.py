from datetime import date

import pytest

from avanza_mcp.core.snapshots import CoreSnapshotsMixin
from avanza_mcp.records import summarize_sold_transactions, transaction_matches_instrument_filters
from avanza_mcp.rendering import open_order_mcp_dict, open_order_remaining_volume


DAY = date(2026, 2, 4)


def booking(ident, side, clock=None, quantity=1, **fields):
    stamp = DAY.isoformat() + ('T' + clock if clock else '')
    return dict({'id': ident, 'type': side, 'account': {'id': 'a'}, 'orderbook': {'id': 'b', 'name': 'Example'},
                 'tradeDate': stamp, 'status': 'BOOKED', 'volume': {'value': quantity}}, **fields)


def envelope(rows):
    return {'transactions': rows, 'transactionsAfterFiltering': len(rows), 'transactionsFilter': {
        'dateRange': {'from': DAY.isoformat(), 'to': DAY.isoformat()}, 'accountIds': None, 'isin': None,
        'transactionTypes': ['BUY', 'SELL'], 'includeClosedAccounts': False, 'includeCancelled': False}}


class ReadOnlyRecovery(CoreSnapshotsMixin):
    def __init__(self, rows, orders=None, stops=None):
        self.rows = rows
        self.orders = orders if orders is not None else {'orders': []}
        self.stops = stops or []

    def get_transactions_details(self, **args):
        assert args['transactions_from'] == args['transactions_to'] == DAY
        return envelope(self.rows)

    def cached_open_order_items(self, avanza, account, *, refresh, require_raw):
        assert refresh and require_raw
        return self.orders, []

    def get_all_stop_losses(self):
        return self.stops

    def cached_portfolio_data(self, avanza, account, *, refresh):
        return {'withOrderbook': [], 'withoutOrderbook': []}

    def stoploss_mcp_row(self, item):
        return {'stop_loss_id': item['id'], 'strategy_metadata_status': 'RECORDED',
                'strategy_intent': 'TACTICAL_RECOVERY', 'strategy_updated_at': '2026-02-04T11:00:00Z',
                'strategy_reason': 'Restore the reviewed 2026-02-04 sold slice.'}

    def snapshot(self):
        return self.sold_today_buyback_state_snapshot(self, 'a', trade_date=DAY)['items']


def test_distinct_exact_bookings_observed_once_but_chronology_alone_never_retires_a_sale():
    late = booking('late', 'BUY', '12:00:00+01:00', 3)
    rows = [late, booking('before', 'BUY', '07:00:00Z'), booking('s2', 'SELL', '10:30:00Z', 2),
            booking('undated-clock', 'BUY'), booking('s1', 'SELL', '09:00:00Z', 4),
            booking('between', 'BUY', '10:00:00Z'), booking('same-clock', 'BUY', '10:00:00+01:00'),
            dict(late), booking('other', 'BUY', '12:00:00Z', account={'id': 'other'}),
            booking('ticker-only-match', 'BUY', '12:00:00Z', orderbook={'id': 'other', 'name': 'Example'})]
    result, = ReadOnlyRecovery(rows).snapshot()
    assert result['sell_count'] == 2
    assert {lot['transaction_id']: lot['economically_unrestored_volume'] for lot in result['sale_lots']} == {'s1': 4, 's2': 2}
    assert result['same_day_buy_fill_volume'] == 7
    fills = {f['transaction_id']: f for f in result['same_day_buy_fills']}
    assert {ident: f['strictly_earlier_sale_count'] for ident, f in fills.items()} == {
        'before': 0, 'same-clock': 0, 'undated-clock': 0, 'between': 1, 'late': 2}
    assert fills['between']['sole_chronological_candidate_sale_id'] == 's1'
    assert fills['late']['sole_chronological_candidate_sale_id'] is None
    assert result['attributed_buy_fill_volume'] == 0
    assert result['economically_unrestored_volume'] == result['missing_buyback_volume'] == 6


@pytest.mark.parametrize('bad', [
    {'totalElements': 2}, {'hasMore': True}, {'nextCursor': 'next'}, {'transactionsAfterFiltering': None},
    {'error': 'unavailable'}, {'transactionsFilter': {}}, {'transactions': [None]}, {'items': []}, {'truncated': True},
])
def test_incomplete_sale_window_never_reports_empty_or_repaired(bad):
    payload = envelope([booking('s', 'SELL')]) | bad
    with pytest.raises(ValueError):
        summarize_sold_transactions(payload, account_id='a', day=DAY, cap=5000)


def test_login_wide_cap_detected_before_account_filter_and_true_empty_accepted():
    payload = envelope([booking('foreign', 'BUY', account={'id': 'other'})])
    with pytest.raises(ValueError, match='truncated'):
        summarize_sold_transactions(payload, account_id='a', day=DAY, cap=1)
    assert summarize_sold_transactions(envelope([]), account_id='a', day=DAY, cap=1) == []


@pytest.mark.parametrize('bad', [
    {'account': {'name': 'a'}}, {'accountId': 'other'}, {'orderBookId': 'other'}, {'orderbook': {'name': 'Example'}},
    {'transactionId': 'other-id'}, {'id': ''}, {'id': True}, {'id': 'intra-day-1'}, {'intraday': True},
    {'status': ''}, {'status': 'UNKNOWN'}, {'status': 'CANCELLED'}, {'state': 'CANCELLED'}, {'cancelled': True},
    {'cancelDate': '2026-02-04'}, {'side': 'SELL'}, {'tradeDate': '2026-02-03'}, {'volume': True},
])
def test_ambiguous_buy_evidence_blocks_sale_reconciliation(bad):
    with pytest.raises(ValueError):
        ReadOnlyRecovery([booking('sale', 'SELL'), booking('buy', 'BUY', '12:00:00Z') | bad]).snapshot()


def test_intraday_fills_are_visible_but_never_booked_or_credited():
    sell = booking('intra-day-s', 'SELL', quantity=-3, tradeDate=None, date='2026-02-04T10:00:00.123',
                   status=None, intraday=True, cancelled=False)
    buy = booking('intra-day-b', 'BUY', '12:00:00Z', 2, status=None, intraday=True, cancelled=False)
    row, = ReadOnlyRecovery([sell, buy, dict(sell)]).snapshot()
    assert [(f['side'], f['volume']) for f in row['provisional_fills']] == [('SELL', 3), ('BUY', 2)]
    assert all(f['booking_status'] == 'UNBOOKED' and not f['recovery_credit'] for f in row['provisional_fills'])
    assert row['sale_lots'] == row['same_day_buy_fills'] == row['transactions'] == []
    assert row['sold_volume'] == row['sell_count'] == row['attributed_active_buyback_volume'] == 0
    assert row['avg_sell_price'] is None

    row, = ReadOnlyRecovery([sell, booking('posted', 'SELL', '09:00:00Z', 4), buy]).snapshot()
    assert [lot['transaction_id'] for lot in row['sale_lots']] == ['posted']
    assert row['sold_volume'] == row['missing_buyback_volume'] == row['economically_unrestored_volume'] == 4
    assert row['same_day_buy_fill_volume'] == row['attributed_buy_fill_volume'] == 0


@pytest.mark.parametrize('bad', [
    {'status': 'CANCELLED'}, {'cancelled': True}, {'cancelDate': '2026-02-04'}, {'intraday': 1},
    {'id': 'intra-day-'}, {'status': 'BOOKED'}, {'intraday': False}, {'cancelled': None},
    {'volume': 0}, {'tradeDate': None, 'date': '2026-02-03'}, {'tradeDate': None},
])
def test_invalid_intraday_observations_still_fail_closed(bad):
    with pytest.raises(ValueError):
        ReadOnlyRecovery([booking('intra-day-s', 'SELL', status=None, intraday=True, cancelled=False) | bad]).snapshot()


def test_conflicting_repeat_booking_rejected_and_identical_economics_under_different_ids_preserved():
    sale = booking('sale', 'SELL', '09:00:00Z', 2)
    result, = ReadOnlyRecovery([sale, dict(sale), sale | {'id': 'second'}]).snapshot()
    assert result['sell_count'] == 2 and result['sold_volume'] == 4
    with pytest.raises(ValueError, match='Conflicting rows'):
        ReadOnlyRecovery([sale, sale | {'volume': 3}]).snapshot()


@pytest.mark.parametrize('changes', [{'state': 'CANCELLED'}, {'orderBookId': 'elsewhere'}, {'accountId': 'other'},
                                     {'account': {'name': 'Main'}}, {'cancelled': True}])
def test_scoped_transaction_filter_never_matches_ambiguous_execution(changes):
    assert not transaction_matches_instrument_filters(booking('a1', 'BUY') | changes, account_id='a',
                                                      orderbook_id='b', account_name='Main', executed_only=True)


@pytest.mark.parametrize(('row', 'filled', 'pending'), [
    ({'status': 'PENDING', 'volume': 10, 'filledVolume': 4}, 4, 6),
    ({'status': 'PARTIALLY_FILLED', 'volume': 10, 'remainingQuantity': 6}, 4, 6),
    ({'status': 'CANCELLED', 'volume': 10, 'filledQuantity': 4}, 4, 0),
    ({'status': 'CANCELLED', 'volume': 10, 'remainingVolume': 6, 'filledVolume': 4}, 4, 0),
    ({'status': 'CANCELLED', 'volume': 10, 'remainingVolume': 7, 'filledVolume': 4}, 4, None),
    ({'status': 'CANCELLED', 'volume': 10, 'remainingVolume': 0}, None, 0),
    ({'status': 'FILLED', 'volume': 10}, 10, 0),
    ({'status': 'UNRECOGNIZED', 'volume': 10}, None, None),
    ({'status': 'ERROR', 'volume': 10, 'filledVolume': 4}, 4, None),
    ({'status': 'OPEN', 'cancelDate': '2026-02-04', 'volume': 10}, None, None),
    ({'status': 'OPEN', 'cancelled': True, 'volume': 10}, None, None),
    ({'status': 'PARTIALLY_FILLED', 'volume': 10}, None, None),
    ({'status': 'OPEN', 'volume': 10, 'filledVolume': 4, 'remainingQuantity': 7}, 4, None),
    ({'status': 'OPEN', 'volume': 10, 'filledVolume': 4, 'filledQuantity': 3}, None, None),
    ({'status': 'OPEN', 'state': 'FILLED', 'volume': 10}, None, None),
    ({'status': 'OPEN', 'volume': {'value': 10, 'unit': 'SEK'}}, None, None),
])
def test_remaining_shares_never_replaces_executed_partial_with_total_order(row, filled, pending):
    normalized = open_order_mcp_dict(row)
    assert open_order_remaining_volume(row) == normalized['remaining_volume'] == pending
    assert normalized['filled_volume'] == filled


def test_partial_cancelled_child_visible_without_pending_or_economic_repair_credit():
    order = {'orderId': 'live', 'accountId': 'a', 'orderBookId': 'b', 'side': 'BUY',
             'status': 'PARTIALLY_FILLED', 'volume': 10, 'filledVolume': 4}
    orders = {'orders': [order], 'cancelledOrders': [order | {'orderId': 'cancelled', 'status': 'CANCELLED'}]}
    result, = ReadOnlyRecovery([booking('s', 'SELL', '08:00:00', 8)], orders).snapshot()
    assert result['open_buy_order_volume'] == 6 and result['attributed_open_buyback_volume'] == 0
    assert [row['Order ID'] for row in result['generated_open_orders']] == ['live']
    assert {row['Order ID']: row['filled_volume'] for row in result['observed_regular_orders']} == {'live': 4, 'cancelled': 4}
    assert result['same_day_buy_fill_volume'] == 0 and result['economically_unrestored_volume'] == 8
    orders['orders'].append(order | {'orderId': 'unresolved', 'status': 'UNKNOWN'})
    result, = ReadOnlyRecovery([booking('s', 'SELL')], orders).snapshot()
    assert result['order_exposure_complete'] is False and result['open_buy_order_volume'] is None
    assert [row['Order ID'] for row in result['unknown_regular_orders']] == ['unresolved']


def test_reviewed_stop_reserves_one_identified_lot_without_retiring_it():
    stop = {'id': 'stop', 'accountId': 'a', 'orderBookId': 'b', 'status': 'ACTIVE',
            'order': {'type': 'BUY', 'volume': 2}, 'trigger': {'valueType': 'percentage', 'value': 5}}
    first = booking('s', 'SELL', '09:00:00Z', 3)
    row, = ReadOnlyRecovery([first], stops=[stop]).snapshot()
    assert row['missing_buyback_volume'] == 1 and row['economically_unrestored_volume'] == 3
    assert row['sale_lots'][0]['reserved_volume'] == 2
    row, = ReadOnlyRecovery([first, booking('s2', 'SELL', '10:00:00Z')], stops=[stop]).snapshot()
    assert row['missing_buyback_volume'] == 4 and row['attributed_active_buyback_volume'] == 0
    row, = ReadOnlyRecovery([first | {'tradeDate': DAY.isoformat()}], stops=[stop]).snapshot()
    assert row['missing_buyback_volume'] == 3 and row['attributed_active_buyback_volume'] == 0
    for conflict in ({'cancelled': True}, {'cancelDate': '2026-02-04'}):
        with pytest.raises(ValueError, match='Unresolved sale-book stop status'):
            ReadOnlyRecovery([first], stops=[stop | conflict]).snapshot()
    after_review = first | {'tradeDate': DAY.isoformat() + 'T12:00:00Z'}
    row, = ReadOnlyRecovery([after_review], stops=[stop]).snapshot()
    assert row['missing_buyback_volume'] == 3 and row['attributed_active_buyback_volume'] == 0
    row, = ReadOnlyRecovery([first], stops=[stop | {'status': 'ERROR'}]).snapshot()
    assert row['order_exposure_complete'] is False
    assert row['failed_buy_stops'] == [{'stop_loss_id': 'stop', 'status': 'ERROR'}]


def test_grouped_order_must_agree_with_account_and_lot_before_it_can_change_exposure():
    order = {'orderId': 'one', 'accountId': 'a', 'orderBookId': 'b', 'status': 'OPEN', 'volume': 8}
    conflicting = {'accounts': [{'id': 'elsewhere', 'buyOrders': [order], 'sellOrders': []}]}
    with pytest.raises(ValueError, match='account ID'):
        ReadOnlyRecovery([booking('s', 'SELL')], conflicting).snapshot()
    for changes in ({'id': 'different'}, {'orderbook': {'id': 'different'}}):
        with pytest.raises(ValueError, match='ambiguous native'):
            ReadOnlyRecovery([booking('s', 'SELL')], {'buyOrders': [order | changes], 'sellOrders': []}).snapshot()

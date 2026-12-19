from datetime import date, datetime, timezone
from pathlib import Path

from collector.parser import (
    detect_login_or_challenge_page,
    parse_accounts_page,
    parse_cf_page,
    parse_portfolio_balances,
)
from collector.session import convert_browser_cookies_to_storage_state, get_session_status, save_storage_state


def test_cookie_editor_conversion_and_persistence(tmp_path: Path) -> None:
    state_file = tmp_path / "storageState.json"
    cookies = [
        {
            "name": "_mf_session",
            "value": "abc123",
            "domain": ".moneyforward.com",
            "path": "/",
            "expirationDate": 1893456000.0,
            "httpOnly": True,
            "secure": True,
            "sameSite": "no_restriction",
        }
    ]
    converted = convert_browser_cookies_to_storage_state(cookies)
    assert converted["cookies"][0]["sameSite"] == "None"
    assert converted["cookies"][0]["expires"] == 1893456000.0

    res = save_storage_state(cookies=cookies, state_file=state_file)
    assert res["saved"] is True
    assert res["cookie_count"] == 1
    status = get_session_status(state_file=state_file)
    assert status["has_session"] is True
    assert status["cookie_count"] == 1


def test_detect_login_or_challenge_page() -> None:
    assert detect_login_or_challenge_page("https://id.moneyforward.com/sign_in", "<html></html>") is not None
    assert detect_login_or_challenge_page("https://moneyforward.com/accounts", "<div>ワンタイムパスワード</div>") is not None
    assert detect_login_or_challenge_page("https://moneyforward.com/accounts", "<table id='account-table'></table>") is None


def test_parse_accounts_portfolio_and_cf_pages() -> None:
    accounts_html = """
    <html><body>
      <table id="account-table">
        <tbody>
          <tr>
            <td><a href="/accounts/show/mufg_123">三菱UFJ銀行</a></td>
            <td class="account-status">正常</td>
            <td class="number">1,250,000円</td>
          </tr>
          <tr>
            <td><a href="/accounts/show/rakuten_456">楽天カード</a></td>
            <td class="account-status">正常</td>
            <td class="number">-64,200円</td>
          </tr>
          <tr>
            <td><a href="/accounts/show/paypay_789">PayPayカード</a></td>
            <td class="account-status">要認証（再連携してください）</td>
            <td class="number">18,500円</td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    insts, accts, bals, name_map = parse_accounts_page(accounts_html, as_of_dt=now)

    assert len(insts) == 3
    inst_by_id = {i["external_id"]: i for i in insts}
    assert inst_by_id["mf-mufg_123"]["status"] == "ok"
    assert inst_by_id["mf-paypay_789"]["status"] == "needs_reauth"

    acct_by_id = {a["external_id"]: a for a in accts}
    assert acct_by_id["mf-mufg_123"]["account_type"] == "checking"
    assert acct_by_id["mf-rakuten_456"]["account_type"] == "credit_card"
    assert acct_by_id["mf-paypay_789"]["account_type"] == "credit_card"

    bal_by_id = {b["account_external_id"]: b for b in bals}
    assert bal_by_id["mf-mufg_123"]["balance_minor"] == 1250000
    # Bank-only balances: credit cards should not emit balance snapshots
    assert "mf-rakuten_456" not in bal_by_id
    assert "mf-paypay_789" not in bal_by_id

    portfolio_html = """
    <html><body>
      <section id="portfolio_det_depo">
        <table><tbody>
          <tr><td>三菱UFJ銀行</td><td>1,300,000円</td></tr>
        </tbody></table>
      </section>
    </body></html>
    """
    port_bals = parse_portfolio_balances(portfolio_html, name_map, as_of_dt=now)
    assert len(port_bals) == 1
    assert port_bals[0]["account_external_id"] == "mf-mufg_123"
    assert port_bals[0]["balance_minor"] == 1300000

    cf_html = """
    <html><body>
      <div class="fc-header-title"><h2>2026/12/01 - 2026/12/31</h2></div>
      <table id="cf-detail-table">
        <tbody>
          <tr id="js-transaction-9001" class="transaction_list">
            <td class="date">12/14(月)</td>
            <td class="content">セブン−イレブン</td>
            <td class="amount">-840円</td>
            <td class="note">楽天カード</td>
            <td class="lctg">食費</td>
            <td class="mctg">コンビニ</td>
          </tr>
          <tr id="js-transaction-9002" class="transaction_list transfer">
            <td class="date">12/27(日)</td>
            <td class="content">楽天カード引き落とし</td>
            <td class="amount">-64,200円 (振替)</td>
            <td class="note">三菱UFJ銀行</td>
            <td class="lctg">振替</td>
            <td class="mctg"></td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """
    txs, disc_insts, disc_accts = parse_cf_page(cf_html, name_map, fallback_date=date(2026, 12, 18))
    assert len(disc_insts) == 0
    assert len(disc_accts) == 0
    assert len(txs) == 2

    tx1, tx2 = txs
    assert tx1["external_id"] == "mf-tx-9001"
    assert tx1["account_external_id"] == "mf-rakuten_456"
    assert tx1["transacted_date"] == "2026-12-14"
    assert tx1["amount_minor"] == -840
    assert tx1["is_transfer"] is False
    assert tx1["source_category"] == "食費 / コンビニ"

    assert tx2["external_id"] == "mf-tx-9002"
    assert tx2["account_external_id"] == "mf-mufg_123"
    assert tx2["amount_minor"] == -64200
    assert tx2["is_transfer"] is True

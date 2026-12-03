import io
import os
import sqlite3
from datetime import datetime

import pytest

os.environ["ADMIN_PASSWORD"] = "test-password"

from app import Trade, TradeScreenshot, User, create_app, db


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        }
    )
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as session:
        return session["csrf_token"]


def register(client, username="alice", display_name="Alice", password="password-123"):
    return client.post(
        "/register",
        data={
            "csrf_token": csrf(client),
            "username": username,
            "display_name": display_name,
            "password": password,
            "password_confirmation": password,
        },
        follow_redirects=True,
    )


def login(client, username="alice", password="password-123"):
    return client.post(
        "/login",
        data={
            "csrf_token": csrf(client),
            "username": username,
            "password": password,
        },
        follow_redirects=True,
    )


def logout(client):
    return client.post(
        "/logout", data={"csrf_token": csrf(client)}, follow_redirects=True
    )


def test_feedback_page_links_to_owner_email(client):
    response = client.get("/feedback")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "问题反馈" in page
    assert "1936027747@qq.com" in page
    assert 'href="mailto:1936027747@qq.com"' in page
    assert 'id="feedback-form"' in page
    assert "encodeURIComponent" in page

    home = client.get("/").get_data(as_text=True)
    assert 'href="/feedback"' in home
    assert 'href="/static/favicon.png"' in home


def add_trade(
    client,
    *,
    symbol="XAUUSD",
    entry_price="4180.50",
    exit_price="4188.20",
    volume="0.10",
    profit="9999.00",
    notes="按计划突破入场",
):
    return client.post(
        "/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": symbol,
            "side": "BUY",
            "open_time": "2026-11-28T09:15",
            "close_time": "2026-11-28T10:42",
            "volume": volume,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "profit": profit,
            "commission": "-1.40",
            "swap": "0",
            "notes": notes,
        },
        follow_redirects=True,
    )


def test_health_home_and_admin_seed(client, app):
    assert client.get("/healthz").json == {"status": "ok"}
    home = client.get("/")
    assert home.status_code == 200
    assert "站长" not in home.get_data(as_text=True)
    assert client.get("/traders/admin").status_code == 404
    with app.app_context():
        admin = db.session.query(User).filter_by(username="admin").one()
        assert admin.is_admin


def test_registration_login_and_dashboard(client, app):
    response = register(client)
    assert response.status_code == 200
    assert "Alice的交易台" in response.get_data(as_text=True)
    logout(client)
    assert login(client).status_code == 200
    with app.app_context():
        assert db.session.query(User).filter_by(username="alice").count() == 1


def test_user_trade_journal_is_public(client, app):
    register(client)
    response = add_trade(client)
    assert response.status_code == 200
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        trade_id = trade.id
        assert trade.user.username == "alice"
        assert str(trade.net_profit) == "75.60"

    public = client.get("/").get_data(as_text=True)
    assert "XAUUSD" in public
    assert "+75.60" in public
    profile = client.get("/traders/alice").get_data(as_text=True)
    assert "按计划突破入场" in profile
    detail = client.get(f"/trades/{trade_id}").get_data(as_text=True)
    assert "交易日志与复盘" in detail
    assert "按计划突破入场" in detail
    assert "0.10" in detail
    assert "4180.50 → 4188.20" in detail
    assert "0.1000" not in detail
    assert "4180.50000000" not in detail


def test_structured_journal_fields_are_saved(client, app):
    register(client)
    form_page = client.get("/trades/new").get_data(as_text=True)
    assert "XAUUSD / 黄金" in form_page
    assert "BTC / 比特币" in form_page
    assert 'name="entry_logic"' in form_page
    assert 'name="risk_plan"' in form_page
    assert "交易盈亏（自动计算）" in form_page
    response = client.post(
        "/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": "USTEC",
            "side": "BUY",
            "open_time": "2026-11-28T09:15",
            "volume": "0.10",
            "profit": "25",
            "commission": "-1",
            "swap": "0",
            "entry_logic": "趋势回踩后重新站稳",
            "risk_plan": "前低止损，风险不超过 1%",
            "execution": "按计划入场，没有追单",
            "emotion": "平静",
            "strengths": "等待了确认信号",
            "improvements": "可以更早移动保护止损",
            "next_action": "继续等待收盘确认",
            "extra_notes": "美盘开盘后的机会",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="USTEC").one()
        trade_id = trade.id
        assert "【进场逻辑】\n趋势回踩后重新站稳" in trade.notes
        assert "【风险计划】\n前低止损，风险不超过 1%" in trade.notes
        assert "【下次行动】\n继续等待收盘确认" in trade.notes
    edit_page = client.get(f"/trades/{trade_id}/edit").get_data(as_text=True)
    assert "趋势回踩后重新站稳" in edit_page
    assert "继续等待收盘确认" in edit_page


def test_users_cannot_edit_each_others_trades(client, app):
    register(client, "alice", "Alice")
    add_trade(client)
    with app.app_context():
        trade_id = db.session.query(Trade).filter_by(symbol="XAUUSD").one().id
    logout(client)
    register(client, "bob", "Bob")
    assert client.get(f"/trades/{trade_id}/edit").status_code == 404
    response = client.post(
        f"/trades/{trade_id}/delete",
        data={"csrf_token": csrf(client)},
        follow_redirects=False,
    )
    assert response.status_code == 404


def test_leaderboard_orders_by_net_profit(client):
    register(client, "alice", "Alice")
    add_trade(client, symbol="EURUSD", entry_price="1.1000", exit_price="1.1010")
    logout(client)
    register(client, "bob", "Bob")
    add_trade(client, symbol="GBPUSD", entry_price="1.2000", exit_price="1.2100")
    board = client.get("/leaderboard").get_data(as_text=True)
    assert board.index("Bob") < board.index("Alice")
    assert "站长" not in board


def test_manual_trade_profit_is_calculated_server_side(client, app):
    register(client)
    add_trade(
        client,
        symbol="XAUUSD",
        entry_price="5638.22",
        exit_price="5640.22",
        volume="1",
        profit="999999.00",
    )
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        assert str(trade.profit) == "200.00"
        assert trade.source == "manual"


def test_multiple_partial_closes_are_added_to_total_profit(client, app):
    register(client)
    form_page = client.get("/trades/new").get_data(as_text=True)
    assert 'name="open_time_clock"' in form_page
    assert 'name="close_time_clock"' in form_page
    assert 'name="close_date"' in form_page
    assert "默认当天" in form_page
    assert "添加一次减仓" in form_page

    response = client.post(
        "/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": "XAUUSD",
            "side": "BUY",
            "open_date": "2026-12-02",
            "open_time_clock": "09:15",
            "close_date": "2026-12-02",
            "close_time_clock": "",
            "volume": "0.10",
            "entry_price": "3600",
            "exit_price": "",
            "partial_close_volume": ["0.08", "0.02"],
            "partial_close_price": ["3602", "3605"],
            "partial_close_time": ["2026-12-02T09:30", "2026-12-02T09:45"],
            "commission": "0",
            "swap": "0",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200

    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        trade_id = trade.id
        assert str(trade.profit) == "26.00"
        assert str(trade.closed_volume) == "0.1000"
        assert str(trade.remaining_volume) == "0.0000"
        assert trade.open_time.strftime("%Y-%m-%d %H:%M") == "2026-12-02 09:15"
        assert trade.close_time.strftime("%Y-%m-%d %H:%M") == "2026-12-02 09:45"
        assert len(trade.partial_closes) == 2

    detail = client.get(f"/trades/{trade_id}").get_data(as_text=True)
    assert "减仓记录" in detail
    assert "系统已计入上方总盈利" in detail
    assert "3602.00" in detail
    assert "3605.00" in detail


def test_partial_close_volume_cannot_exceed_open_volume(client):
    register(client)
    response = client.post(
        "/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": "XAUUSD",
            "side": "BUY",
            "open_time": "2026-12-02T09:15",
            "volume": "0.10",
            "entry_price": "3600",
            "partial_close_volume": ["0.08", "0.03"],
            "partial_close_price": ["3602", "3605"],
            "commission": "0",
            "swap": "0",
        },
        follow_redirects=True,
    )
    assert response.status_code == 400
    assert "全部减仓手数之和不能超过开仓总手数" in response.get_data(as_text=True)


def test_close_time_uses_today_style_date_and_clock_fields(client, app):
    register(client)
    response = client.post(
        "/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": "XAUUSD",
            "side": "SELL",
            "open_date": "2026-12-02",
            "open_time_clock": "09:15",
            "close_date": "2026-12-02",
            "close_time_clock": "10:42",
            "volume": "0.10",
            "entry_price": "3600",
            "exit_price": "3598",
            "commission": "0",
            "swap": "0",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        assert trade.close_time.strftime("%Y-%m-%d %H:%M") == "2026-12-02 10:42"


def test_screenshot_opens_in_same_page_zoom_viewer(client, app):
    register(client)
    add_trade(client)
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        trade.screenshots.extend(
            [
                TradeScreenshot(sequence=1, name="chart-1.png", mime="image/png", data=b"fake-png-one"),
                TradeScreenshot(sequence=2, name="chart-2.png", mime="image/png", data=b"fake-png-two"),
            ]
        )
        trade_id = trade.id
        db.session.commit()

    detail = client.get(f"/trades/{trade_id}").get_data(as_text=True)
    assert 'id="screenshot-viewer"' in detail
    assert 'id="screenshot-zoom-in"' in detail
    assert 'id="screenshot-zoom-out"' in detail
    assert 'id="screenshot-previous"' in detail
    assert 'id="screenshot-next"' in detail
    assert "查看全部截图（2）" in detail
    assert "放大后按住图片拖动" in detail
    assert "stage.addEventListener('pointerdown'" in detail
    assert "stage.scrollLeft = dragStartScrollLeft" in detail
    assert "const fitToWindow = () =>" in detail
    assert "viewport.height / viewerImage.naturalHeight" in detail
    assert "const minimumZoom = 0.05" in detail
    assert "resetButton.addEventListener('click', fitToWindow)" in detail
    assert 'target="_blank"' not in detail


def test_screenshot_upload_supports_picker_drag_drop_and_paste(client):
    register(client)
    page = client.get("/trades/new").get_data(as_text=True)
    assert 'id="screenshot-drop-zone"' in page
    assert 'id="trade-screenshot-input"' in page
    assert 'name="screenshots"' in page
    assert "multiple" in page
    assert 'accept="image/jpeg,image/png,image/webp"' in page
    assert "dropZone.addEventListener('drop'" in page
    assert "document.addEventListener('paste'" in page
    assert "selectedFiles = selectedFiles.concat(validFiles)" in page
    assert "input.files = transfer.files" in page
    assert "每次 Ctrl+V 都会继续添加，不会覆盖前一张" in page


def test_multiple_screenshots_are_saved_without_overwriting(client, app):
    register(client)
    response = client.post(
        "/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": "XAUUSD",
            "side": "BUY",
            "open_date": "2026-12-02",
            "open_time_clock": "09:15",
            "volume": "0.10",
            "entry_price": "3600",
            "exit_price": "3601",
            "commission": "0",
            "swap": "0",
            "screenshots": [
                (io.BytesIO(b"first-image"), "first.png", "image/png"),
                (io.BytesIO(b"second-image"), "second.png", "image/png"),
            ],
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200

    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        trade_id = trade.id
        assert [stored.name for stored in trade.screenshots] == ["first.png", "second.png"]
        screenshot_ids = [stored.id for stored in trade.screenshots]

    detail = client.get(f"/trades/{trade_id}").get_data(as_text=True)
    assert "查看全部截图（2）" in detail
    for screenshot_id in screenshot_ids:
        assert f'/screenshots/{screenshot_id}' in detail


def test_existing_screenshot_can_be_removed_when_editing(client, app):
    register(client)
    add_trade(client)
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="XAUUSD").one()
        trade.screenshots.extend(
            [
                TradeScreenshot(sequence=1, name="keep.png", mime="image/png", data=b"keep"),
                TradeScreenshot(sequence=2, name="remove.png", mime="image/png", data=b"remove"),
            ]
        )
        trade_id = trade.id
        db.session.commit()
        keep_id, remove_id = [stored.id for stored in trade.screenshots]

    edit_page = client.get(f"/trades/{trade_id}/edit").get_data(as_text=True)
    assert 'id="removed-screenshot-inputs"' in edit_page
    assert 'data-remove-screenshot' in edit_page
    assert "可逐张删除" in edit_page
    assert f'/screenshots/{keep_id}' in edit_page
    assert f'/screenshots/{remove_id}' in edit_page

    response = client.post(
        f"/trades/{trade_id}/edit",
        data={
            "csrf_token": csrf(client),
            "symbol": "XAUUSD",
            "side": "BUY",
            "open_time": "2026-11-28T09:15",
            "close_time": "2026-11-28T10:42",
            "volume": "0.10",
            "entry_price": "4180.50",
            "exit_price": "4188.20",
            "commission": "-1.40",
            "swap": "0",
            "remove_screenshot_ids": str(remove_id),
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        trade = db.session.get(Trade, trade_id)
        assert [stored.id for stored in trade.screenshots] == [keep_id]


def test_latest_journals_show_two_before_scrolling(client):
    page = client.get("/").get_data(as_text=True)
    assert 'id="latest-journals-scroll"' in page
    assert 'aria-label="最新交易日志，可滚动查看更多"' in page
    assert "if (cards.length <= 2) return" in page
    assert "cards[0].getBoundingClientRect().height" in page
    assert "cards[1].getBoundingClientRect().height" in page
    assert "list.classList.add('is-scrollable')" in page


def test_latest_journals_are_ordered_by_publish_time_not_trade_time(client, app):
    register(client)
    add_trade(
        client,
        symbol="XAUUSD",
        entry_price="4100",
        exit_price="4101",
        notes="先发布但交易时间较新",
    )
    add_trade(
        client,
        symbol="BTCUSD",
        entry_price="90000",
        exit_price="90100",
        notes="后发布但交易时间较旧",
    )
    with app.app_context():
        trades = db.session.query(Trade).order_by(Trade.id).all()
        trades[0].open_time = datetime(2026, 12, 2, 12, 0)
        trades[0].created_at = datetime(2026, 12, 2, 8, 0)
        trades[1].open_time = datetime(2026, 11, 1, 12, 0)
        trades[1].created_at = datetime(2026, 12, 2, 9, 0)
        db.session.commit()

    page = client.get("/").get_data(as_text=True)
    assert page.index("后发布但交易时间较旧") < page.index("先发布但交易时间较新")


def test_csv_import_is_owned_by_current_user(client, app):
    register(client)
    csv_data = (
        "Open Time,Close Time,Symbol,Side,Volume,Entry Price,Exit Price,Profit,Commission,Swap,Notes\n"
        "2026-11-29 14:08:00,2026-11-29 14:35:00,EURUSD,SELL,0.20,1.1592,1.16005,-17,-0.8,0,止损执行正常\n"
    ).encode("utf-8")
    response = client.post(
        "/import",
        data={
            "csrf_token": csrf(client),
            "csv_file": (io.BytesIO(csv_data), "sample.csv"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "已导入 1 条记录" in response.get_data(as_text=True)
    with app.app_context():
        trade = db.session.query(Trade).filter_by(symbol="EURUSD").one()
        assert trade.user.username == "alice"
        assert str(trade.net_profit) == "-17.80"


def test_login_rejects_wrong_password(client):
    register(client)
    logout(client)
    response = login(client, password="wrong-password")
    assert "用户名或密码不正确" in response.get_data(as_text=True)


def test_legacy_trade_schema_is_migrated_and_backfilled(tmp_path):
    database_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(database_path)
    connection.executescript(
        """
        CREATE TABLE trade (
            id INTEGER PRIMARY KEY,
            open_time DATETIME NOT NULL,
            close_time DATETIME,
            symbol VARCHAR(32) NOT NULL,
            side VARCHAR(8) NOT NULL,
            volume NUMERIC(18,4),
            entry_price NUMERIC(24,8),
            exit_price NUMERIC(24,8),
            profit NUMERIC(18,2),
            commission NUMERIC(18,2),
            swap NUMERIC(18,2),
            notes TEXT,
            screenshot_name VARCHAR(255),
            screenshot_mime VARCHAR(64),
            screenshot_data BLOB,
            source VARCHAR(32),
            created_at DATETIME
        );
        INSERT INTO trade (
            id, open_time, symbol, side, volume, profit, commission, swap, notes, source,
            screenshot_name, screenshot_mime, screenshot_data
        ) VALUES (
            1, '2026-11-28 09:15:00', 'XAUUSD', 'BUY', 0.1, 12, -1, 0, '旧日志', 'manual',
            'legacy.png', 'image/png', X'89504E47'
        );
        """
    )
    connection.commit()
    connection.close()

    legacy_app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
        }
    )
    with legacy_app.app_context():
        trade = db.session.get(Trade, 1)
        assert trade.user.username == "admin"
        assert trade.notes == "旧日志"
        assert len(trade.screenshots) == 1
        assert trade.screenshots[0].name == "legacy.png"
        assert trade.screenshot_data is None

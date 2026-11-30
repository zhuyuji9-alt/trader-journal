import io
import os

import pytest

os.environ["ADMIN_PASSWORD"] = "test-password"

from app import Trade, create_app, db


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


def login(client):
    return client.post(
        "/login",
        data={"csrf_token": csrf(client), "password": "test-password"},
        follow_redirects=True,
    )


def test_health_and_empty_dashboard(client):
    assert client.get("/healthz").json == {"status": "ok"}
    response = client.get("/")
    assert response.status_code == 200
    assert "还没有交易记录" in response.get_data(as_text=True)


def test_manual_trade_is_public(client, app):
    assert login(client).status_code == 200
    response = client.post(
        "/admin/trades/new",
        data={
            "csrf_token": csrf(client),
            "symbol": "XAUUSD",
            "side": "BUY",
            "open_time": "2026-11-28T09:15",
            "close_time": "2026-11-28T10:42",
            "volume": "0.10",
            "entry_price": "4180.50",
            "exit_price": "4188.20",
            "profit": "77.00",
            "commission": "-1.40",
            "swap": "0",
            "notes": "测试记录",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    public = client.get("/").get_data(as_text=True)
    assert "XAUUSD" in public
    assert "+75.60" in public
    with app.app_context():
        assert db.session.query(Trade).count() == 1


def test_csv_import(client, app):
    login(client)
    csv_data = (
        "Open Time,Close Time,Symbol,Side,Volume,Entry Price,Exit Price,Profit,Commission,Swap,Notes\n"
        "2026-11-29 14:08:00,2026-11-29 14:35:00,EURUSD,SELL,0.20,1.1592,1.16005,-17,-0.8,0,止损执行正常\n"
    ).encode("utf-8")
    response = client.post(
        "/admin/import",
        data={"csrf_token": csrf(client), "csv_file": (io.BytesIO(csv_data), "sample.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "已导入 1 条记录" in response.get_data(as_text=True)
    with app.app_context():
        trade = db.session.query(Trade).one()
        assert trade.symbol == "EURUSD"
        assert str(trade.net_profit) == "-17.80"


def test_login_rejects_wrong_password(client):
    response = client.post(
        "/login",
        data={"csrf_token": csrf(client), "password": "wrong"},
        follow_redirects=True,
    )
    assert "密码不正确" in response.get_data(as_text=True)

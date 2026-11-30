from __future__ import annotations

import csv
import hmac
import io
import os
import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import DateTime, LargeBinary, Numeric, String, Text, func, select
from sqlalchemy.orm import Mapped, mapped_column
from werkzeug.security import check_password_hash


db = SQLAlchemy()

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_SCREENSHOT_BYTES = 3 * 1024 * 1024


class Trade(db.Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    close_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(18, 4), default=0)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    profit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    commission: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    swap: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    notes: Mapped[str] = mapped_column(Text, default="")
    screenshot_name: Mapped[str | None] = mapped_column(String(255))
    screenshot_mime: Mapped[str | None] = mapped_column(String(64))
    screenshot_data: Mapped[bytes | None] = mapped_column(LargeBinary)
    source: Mapped[str] = mapped_column(String(32), default="manual")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    @property
    def net_profit(self) -> Decimal:
        return (self.profit or Decimal("0")) + (self.commission or Decimal("0")) + (
            self.swap or Decimal("0")
        )


def _database_url() -> str:
    value = os.getenv("DATABASE_URL", "sqlite:///trader_journal.db")
    if value.startswith("postgres://"):
        value = "postgresql://" + value.removeprefix("postgres://")
    return value


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
        SQLALCHEMY_DATABASE_URI=_database_url(),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=12 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    @app.before_request
    def protect_forms():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        if request.method == "POST":
            token = request.form.get("csrf_token", "")
            if not hmac.compare_digest(token, session.get("csrf_token", "")):
                abort(400, "表单已过期，请刷新页面后重试。")

    @app.context_processor
    def inject_template_values():
        return {"csrf_token": session.get("csrf_token", ""), "is_admin": bool(session.get("admin"))}

    @app.template_filter("money")
    def money(value):
        return f"{Decimal(value or 0):,.2f}"

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("admin"):
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped

    @app.get("/")
    def index():
        trades = db.session.scalars(select(Trade).order_by(Trade.open_time.desc())).all()
        total_net = sum((trade.net_profit for trade in trades), Decimal("0"))
        wins = sum(1 for trade in trades if trade.net_profit > 0)
        losses = sum(1 for trade in trades if trade.net_profit < 0)
        win_rate = (wins / len(trades) * 100) if trades else 0
        return render_template(
            "index.html",
            trades=trades,
            total_net=total_net,
            wins=wins,
            losses=losses,
            win_rate=win_rate,
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            supplied = request.form.get("password", "")
            stored_hash = os.getenv("ADMIN_PASSWORD_HASH", "")
            stored_plain = os.getenv("ADMIN_PASSWORD", "")
            valid = False
            if stored_hash:
                valid = check_password_hash(stored_hash, supplied)
            elif stored_plain:
                valid = hmac.compare_digest(stored_plain, supplied)
            if valid:
                session.clear()
                session["admin"] = True
                session["csrf_token"] = secrets.token_urlsafe(32)
                return redirect(url_for("admin"))
            flash("密码不正确，或尚未在服务器中配置管理员密码。", "error")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("index"))

    @app.get("/admin")
    @admin_required
    def admin():
        trades = db.session.scalars(select(Trade).order_by(Trade.open_time.desc())).all()
        return render_template("admin.html", trades=trades)

    @app.route("/admin/trades/new", methods=["GET", "POST"])
    @admin_required
    def new_trade():
        if request.method == "POST":
            trade = Trade()
            try:
                _populate_trade(trade, request.form, request.files.get("screenshot"))
                db.session.add(trade)
                db.session.commit()
            except ValueError as exc:
                db.session.rollback()
                flash(str(exc), "error")
                return render_template("trade_form.html", trade=None), 400
            flash("交易记录已保存。", "success")
            return redirect(url_for("admin"))
        return render_template("trade_form.html", trade=None)

    @app.route("/admin/trades/<int:trade_id>/edit", methods=["GET", "POST"])
    @admin_required
    def edit_trade(trade_id: int):
        trade = db.get_or_404(Trade, trade_id)
        if request.method == "POST":
            try:
                _populate_trade(trade, request.form, request.files.get("screenshot"))
                db.session.commit()
            except ValueError as exc:
                db.session.rollback()
                flash(str(exc), "error")
                return render_template("trade_form.html", trade=trade), 400
            flash("交易记录已更新。", "success")
            return redirect(url_for("admin"))
        return render_template("trade_form.html", trade=trade)

    @app.post("/admin/trades/<int:trade_id>/delete")
    @admin_required
    def delete_trade(trade_id: int):
        trade = db.get_or_404(Trade, trade_id)
        db.session.delete(trade)
        db.session.commit()
        flash("交易记录已删除。", "success")
        return redirect(url_for("admin"))

    @app.route("/admin/import", methods=["GET", "POST"])
    @admin_required
    def import_csv():
        if request.method == "POST":
            uploaded = request.files.get("csv_file")
            if not uploaded or not uploaded.filename:
                flash("请选择 CSV 文件。", "error")
                return render_template("import.html"), 400
            try:
                rows = _read_csv(uploaded.read())
                trades, skipped = _trades_from_rows(rows)
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template("import.html"), 400
            db.session.add_all(trades)
            db.session.commit()
            flash(f"已导入 {len(trades)} 条记录；跳过 {skipped} 条无效记录。", "success")
            return redirect(url_for("admin"))
        return render_template("import.html")

    @app.get("/screenshots/<int:trade_id>")
    def screenshot(trade_id: int):
        trade = db.get_or_404(Trade, trade_id)
        if not trade.screenshot_data or not trade.screenshot_mime:
            abort(404)
        return send_file(
            io.BytesIO(trade.screenshot_data),
            mimetype=trade.screenshot_mime,
            download_name=trade.screenshot_name or f"trade-{trade.id}",
            max_age=3600,
        )

    @app.get("/sample.csv")
    def sample_csv():
        return send_from_directory(app.root_path, "sample.csv", as_attachment=True)

    @app.get("/healthz")
    def healthz():
        db.session.execute(select(func.count(Trade.id))).scalar_one()
        return {"status": "ok"}

    with app.app_context():
        db.create_all()

    return app


def _populate_trade(trade: Trade, form, screenshot) -> None:
    symbol = form.get("symbol", "").strip().upper()
    if not symbol:
        raise ValueError("交易品种不能为空。")
    side = _normalize_side(form.get("side", ""))
    trade.symbol = symbol[:32]
    trade.side = side
    trade.open_time = _parse_datetime(form.get("open_time", ""), required=True)
    trade.close_time = _parse_datetime(form.get("close_time", ""), required=False)
    trade.volume = _parse_decimal(form.get("volume", "0"), "手数")
    trade.entry_price = _parse_optional_decimal(form.get("entry_price", ""), "入场价")
    trade.exit_price = _parse_optional_decimal(form.get("exit_price", ""), "出场价")
    trade.profit = _parse_decimal(form.get("profit", "0"), "交易盈亏")
    trade.commission = _parse_decimal(form.get("commission", "0"), "手续费")
    trade.swap = _parse_decimal(form.get("swap", "0"), "库存费")
    trade.notes = form.get("notes", "").strip()[:5000]
    trade.source = trade.source or "manual"

    if screenshot and screenshot.filename:
        data = screenshot.read(MAX_SCREENSHOT_BYTES + 1)
        if screenshot.mimetype not in ALLOWED_IMAGE_TYPES:
            raise ValueError("截图仅支持 JPG、PNG 或 WebP。")
        if len(data) > MAX_SCREENSHOT_BYTES:
            raise ValueError("截图不能超过 3 MB。")
        trade.screenshot_name = Path(screenshot.filename).name[:255]
        trade.screenshot_mime = screenshot.mimetype
        trade.screenshot_data = data


def _parse_datetime(value: str, *, required: bool) -> datetime | None:
    value = (value or "").strip()
    if not value:
        if required:
            raise ValueError("开仓时间不能为空。")
        return None
    formats = (
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y.%m.%d %H:%M:%S",
        "%Y.%m.%d %H:%M",
        "%m/%d/%Y %H:%M:%S",
    )
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError(f"无法识别时间：{value}") from exc


def _parse_decimal(value: str, label: str) -> Decimal:
    cleaned = (value or "0").replace(",", "").replace(" ", "")
    try:
        return Decimal(cleaned or "0")
    except InvalidOperation as exc:
        raise ValueError(f"{label}不是有效数字。") from exc


def _parse_optional_decimal(value: str, label: str) -> Decimal | None:
    if not (value or "").strip():
        return None
    return _parse_decimal(value, label)


def _normalize_side(value: str) -> str:
    cleaned = (value or "").strip().lower()
    if cleaned in {"buy", "long", "买", "买入", "多", "做多"}:
        return "BUY"
    if cleaned in {"sell", "short", "卖", "卖出", "空", "做空"}:
        return "SELL"
    raise ValueError("方向必须是 BUY 或 SELL。")


def _read_csv(data: bytes) -> list[dict[str, str]]:
    if not data:
        raise ValueError("CSV 文件为空。")
    text = None
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法识别 CSV 编码，请另存为 UTF-8 后重试。")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("CSV 缺少表头。")
    return [dict(row) for row in reader if any((value or "").strip() for value in row.values())]


def _header_key(value: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (value or "").strip().lower())


ALIASES = {
    "open_time": {"opentime", "timeopen", "openingtime", "开仓时间", "时间", "time"},
    "close_time": {"closetime", "timeclose", "closingtime", "平仓时间"},
    "symbol": {"symbol", "instrument", "market", "品种", "交易品种"},
    "side": {"side", "type", "direction", "方向", "类型"},
    "volume": {"volume", "lots", "lot", "size", "手数", "交易量"},
    "entry_price": {"entryprice", "openprice", "priceopen", "开仓价", "入场价"},
    "exit_price": {"exitprice", "closeprice", "priceclose", "平仓价", "出场价"},
    "profit": {"profit", "pnl", "pl", "grossprofit", "盈亏", "利润"},
    "commission": {"commission", "fee", "fees", "手续费", "佣金"},
    "swap": {"swap", "storage", "库存费", "隔夜利息"},
    "notes": {"comment", "comments", "notes", "备注", "注释"},
}


def _trades_from_rows(rows: list[dict[str, str]]) -> tuple[list[Trade], int]:
    if not rows:
        raise ValueError("CSV 中没有可导入的数据。")
    header_map = {_header_key(key): key for key in rows[0].keys() if key}

    def field_name(name: str) -> str | None:
        for alias in ALIASES[name]:
            if alias in header_map:
                return header_map[alias]
        return None

    columns = {name: field_name(name) for name in ALIASES}
    if not columns["symbol"] or not columns["profit"]:
        raise ValueError("CSV 至少需要包含品种（Symbol）和盈亏（Profit）列。")

    result: list[Trade] = []
    skipped = 0
    for row in rows:
        try:
            get = lambda name, default="": row.get(columns[name], default) if columns[name] else default
            open_time_value = get("open_time")
            open_time = (
                _parse_datetime(open_time_value, required=False)
                if open_time_value
                else datetime.now(timezone.utc)
            )
            trade = Trade(
                open_time=open_time,
                close_time=_parse_datetime(get("close_time"), required=False),
                symbol=(get("symbol") or "").strip().upper()[:32],
                side=_normalize_side(get("side") or "BUY"),
                volume=_parse_decimal(get("volume", "0"), "手数"),
                entry_price=_parse_optional_decimal(get("entry_price"), "入场价"),
                exit_price=_parse_optional_decimal(get("exit_price"), "出场价"),
                profit=_parse_decimal(get("profit", "0"), "盈亏"),
                commission=_parse_decimal(get("commission", "0"), "手续费"),
                swap=_parse_decimal(get("swap", "0"), "库存费"),
                notes=(get("notes") or "").strip()[:5000],
                source="mt5_csv",
            )
            if not trade.symbol:
                raise ValueError("缺少品种")
            result.append(trade)
        except (ValueError, TypeError):
            skipped += 1
    if not result:
        raise ValueError("没有找到可导入的有效交易记录。")
    return result, skipped


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")), debug=True)

from __future__ import annotations

import csv
import hmac
import io
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    LargeBinary,
    Numeric,
    String,
    Text,
    desc,
    func,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash


db = SQLAlchemy()

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_SCREENSHOT_BYTES = 3 * 1024 * 1024
MAX_SCREENSHOT_COUNT = 6
MAX_SCREENSHOTS_TOTAL_BYTES = 12 * 1024 * 1024
FEEDBACK_EMAIL = "1936027747@qq.com"
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{2,24}$")
SYMBOL_CHOICES = (
    ("XAUUSD", "XAUUSD / 黄金"),
    ("XAGUSD", "XAGUSD / 白银"),
    ("BTC", "BTC / 比特币"),
    ("ETH", "ETH / 以太坊"),
    ("USTEC", "USTEC / 纳斯达克"),
    ("US30", "US30 / 道琼斯"),
    ("SPX500", "SPX500 / 标普 500"),
    ("USOIL", "USOIL / 原油"),
    ("EURUSD", "EURUSD / 欧元美元"),
    ("GBPUSD", "GBPUSD / 英镑美元"),
    ("USDJPY", "USDJPY / 美元日元"),
    ("GBPJPY", "GBPJPY / 英镑日元"),
    ("AUDUSD", "AUDUSD / 澳元美元"),
)
SYMBOL_CONTRACT_SIZES = {
    "XAUUSD": Decimal("100"),
    "XAGUSD": Decimal("5000"),
    "BTC": Decimal("1"),
    "ETH": Decimal("1"),
    "USTEC": Decimal("1"),
    "US30": Decimal("1"),
    "SPX500": Decimal("1"),
    "USOIL": Decimal("1000"),
    "EURUSD": Decimal("100000"),
    "GBPUSD": Decimal("100000"),
    "USDJPY": Decimal("100000"),
    "GBPJPY": Decimal("100000"),
    "AUDUSD": Decimal("100000"),
}
JPY_QUOTED_SYMBOLS = {"USDJPY", "GBPJPY"}
JOURNAL_SECTIONS = (
    ("entry_logic", "进场逻辑"),
    ("risk_plan", "风险计划"),
    ("execution", "执行过程"),
    ("emotion", "当时情绪"),
    ("strengths", "做得好的地方"),
    ("improvements", "需要改进的地方"),
    ("next_action", "下次行动"),
    ("extra_notes", "补充备注"),
)


class User(db.Model):
    __tablename__ = "app_user"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(24), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(40), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    trades: Mapped[list["Trade"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Trade(db.Model):
    __tablename__ = "trade"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("app_user.id"), nullable=False, index=True
    )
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
    user: Mapped[User] = relationship(back_populates="trades")
    partial_closes: Mapped[list["TradePartialClose"]] = relationship(
        back_populates="trade",
        cascade="all, delete-orphan",
        order_by="TradePartialClose.sequence",
    )
    screenshots: Mapped[list["TradeScreenshot"]] = relationship(
        back_populates="trade",
        cascade="all, delete-orphan",
        order_by="TradeScreenshot.sequence, TradeScreenshot.id",
    )

    @property
    def net_profit(self) -> Decimal:
        return (self.profit or Decimal("0")) + (self.commission or Decimal("0")) + (
            self.swap or Decimal("0")
        )

    @property
    def closed_volume(self) -> Decimal:
        return sum(
            (partial_close.volume for partial_close in self.partial_closes),
            Decimal("0"),
        )

    @property
    def remaining_volume(self) -> Decimal:
        return max((self.volume or Decimal("0")) - self.closed_volume, Decimal("0"))


class TradeScreenshot(db.Model):
    __tablename__ = "trade_screenshot"

    id: Mapped[int] = mapped_column(primary_key=True)
    trade_id: Mapped[int] = mapped_column(
        ForeignKey("trade.id"), nullable=False, index=True
    )
    sequence: Mapped[int] = mapped_column(default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    trade: Mapped[Trade] = relationship(back_populates="screenshots")


class TradePartialClose(db.Model):
    __tablename__ = "trade_partial_close"

    id: Mapped[int] = mapped_column(primary_key=True)
    trade_id: Mapped[int] = mapped_column(
        ForeignKey("trade.id"), nullable=False, index=True
    )
    sequence: Mapped[int] = mapped_column(default=0, nullable=False)
    close_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    volume: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    trade: Mapped[Trade] = relationship(back_populates="partial_closes")

    @property
    def profit(self) -> Decimal:
        return _calculate_close_leg_profit(
            symbol=self.trade.symbol,
            side=self.trade.side,
            entry_price=self.trade.entry_price,
            close_price=self.price,
            volume=self.volume,
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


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
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    @app.before_request
    def prepare_request():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        g.user = None
        user_id = session.get("user_id")
        if user_id:
            g.user = db.session.get(User, user_id)
            if g.user is None:
                session.clear()
                session["csrf_token"] = secrets.token_urlsafe(32)
        if request.method == "POST":
            token = request.form.get("csrf_token", "")
            if not hmac.compare_digest(token, session.get("csrf_token", "")):
                abort(400, "表单已过期，请刷新页面后重试。")

    @app.context_processor
    def inject_template_values():
        local_now = datetime.now(timezone(timedelta(hours=8)))
        return {
            "csrf_token": session.get("csrf_token", ""),
            "current_user": g.get("user"),
            "symbol_choices": SYMBOL_CHOICES,
            "symbol_contract_sizes": {
                symbol: str(size) for symbol, size in SYMBOL_CONTRACT_SIZES.items()
            },
            "jpy_quoted_symbols": sorted(JPY_QUOTED_SYMBOLS),
            "local_today": local_now.strftime("%Y-%m-%d"),
            "local_time": local_now.strftime("%H:%M"),
            "feedback_email": FEEDBACK_EMAIL,
        }

    @app.template_filter("money")
    def money(value):
        return f"{Decimal(value or 0):,.2f}"

    @app.template_filter("decimal2")
    def decimal2(value):
        return f"{Decimal(value or 0):.2f}"

    def user_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped

    @app.get("/")
    def index():
        trades = db.session.scalars(
            select(Trade)
            .join(User)
            .where(User.is_admin.is_(False))
            .order_by(Trade.created_at.desc(), Trade.id.desc())
            .limit(20)
        ).all()
        return render_template(
            "index.html",
            trades=trades,
            leaderboard=_ranked_users(limit=10),
            community=_community_stats(),
        )

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if g.user is not None:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            username = _normalize_username(request.form.get("username", ""))
            display_name = request.form.get("display_name", "").strip()
            password = request.form.get("password", "")
            confirmation = request.form.get("password_confirmation", "")
            error = _validate_registration(username, display_name, password, confirmation)
            if error:
                flash(error, "error")
                return render_template("register.html"), 400
            if db.session.scalar(select(User).where(User.username == username)):
                flash("这个用户名已经被使用。", "error")
                return render_template("register.html"), 400
            user = User(
                username=username,
                display_name=display_name[:40],
                password_hash=generate_password_hash(password),
            )
            db.session.add(user)
            db.session.commit()
            session.clear()
            session["user_id"] = user.id
            session["csrf_token"] = secrets.token_urlsafe(32)
            flash("账号创建成功，欢迎加入交易记录社区。", "success")
            return redirect(url_for("dashboard"))
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user is not None:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            username = _normalize_username(request.form.get("username", ""))
            password = request.form.get("password", "")
            user = db.session.scalar(select(User).where(User.username == username))
            if user and check_password_hash(user.password_hash, password):
                session.clear()
                session["user_id"] = user.id
                session["csrf_token"] = secrets.token_urlsafe(32)
                destination = request.form.get("next", "")
                return redirect(
                    destination if _is_safe_next(destination) else url_for("dashboard")
                )
            flash("用户名或密码不正确。", "error")
        return render_template("login.html", next_url=request.args.get("next", ""))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("index"))

    @app.get("/leaderboard")
    def leaderboard():
        return render_template("leaderboard.html", leaderboard=_ranked_users())

    @app.get("/feedback")
    def feedback():
        return render_template("feedback.html")

    @app.get("/traders/<username>")
    def profile(username: str):
        user = db.session.scalar(
            select(User).where(
                User.username == _normalize_username(username),
                User.is_admin.is_(False),
            )
        )
        if user is None:
            abort(404)
        trades = db.session.scalars(
            select(Trade)
            .where(Trade.user_id == user.id)
            .order_by(Trade.open_time.desc())
        ).all()
        return render_template(
            "profile.html", profile_user=user, trades=trades, stats=_trade_stats(trades)
        )

    @app.get("/dashboard")
    @user_required
    def dashboard():
        trades = db.session.scalars(
            select(Trade)
            .where(Trade.user_id == g.user.id)
            .order_by(Trade.open_time.desc())
        ).all()
        return render_template("dashboard.html", trades=trades, stats=_trade_stats(trades))

    @app.get("/admin")
    @user_required
    def admin():
        return redirect(url_for("dashboard"))

    @app.route("/trades/new", methods=["GET", "POST"])
    @user_required
    def new_trade():
        if request.method == "POST":
            trade = Trade(user_id=g.user.id)
            try:
                _populate_trade(trade, request.form, request.files.getlist("screenshots"))
                db.session.add(trade)
                db.session.commit()
            except ValueError as exc:
                db.session.rollback()
                flash(str(exc), "error")
                return render_template(
                    "trade_form.html",
                    trade=None,
                    journal=_journal_values(form=request.form),
                    partial_closes=_partial_close_values(form=request.form),
                ), 400
            flash("交易和复盘日志已保存。", "success")
            return redirect(url_for("dashboard"))
        return render_template(
            "trade_form.html",
            trade=None,
            journal=_journal_values(),
            partial_closes=[],
        )

    @app.get("/trades/<int:trade_id>")
    def trade_detail(trade_id: int):
        trade = db.get_or_404(Trade, trade_id)
        if trade.user.is_admin:
            abort(404)
        return render_template("trade_detail.html", trade=trade)

    @app.route("/trades/<int:trade_id>/edit", methods=["GET", "POST"])
    @user_required
    def edit_trade(trade_id: int):
        trade = _owned_trade_or_404(trade_id, g.user.id)
        if request.method == "POST":
            try:
                _populate_trade(trade, request.form, request.files.getlist("screenshots"))
                db.session.commit()
            except ValueError as exc:
                db.session.rollback()
                flash(str(exc), "error")
                return render_template(
                    "trade_form.html",
                    trade=trade,
                    journal=_journal_values(form=request.form),
                    partial_closes=_partial_close_values(form=request.form),
                ), 400
            flash("交易和复盘日志已更新。", "success")
            return redirect(url_for("dashboard"))
        return render_template(
            "trade_form.html",
            trade=trade,
            journal=_journal_values(notes=trade.notes),
            partial_closes=_partial_close_values(trade=trade),
        )

    @app.post("/trades/<int:trade_id>/delete")
    @user_required
    def delete_trade(trade_id: int):
        trade = _owned_trade_or_404(trade_id, g.user.id)
        db.session.delete(trade)
        db.session.commit()
        flash("交易记录已删除。", "success")
        return redirect(url_for("dashboard"))

    @app.route("/import", methods=["GET", "POST"])
    @user_required
    def import_csv():
        if request.method == "POST":
            uploaded = request.files.get("csv_file")
            if not uploaded or not uploaded.filename:
                flash("请选择 CSV 文件。", "error")
                return render_template("import.html"), 400
            try:
                rows = _read_csv(uploaded.read())
                trades, skipped = _trades_from_rows(rows, user_id=g.user.id)
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template("import.html"), 400
            db.session.add_all(trades)
            db.session.commit()
            flash(f"已导入 {len(trades)} 条记录；跳过 {skipped} 条无效记录。", "success")
            return redirect(url_for("dashboard"))
        return render_template("import.html")

    @app.get("/screenshots/<int:screenshot_id>")
    def screenshot(screenshot_id: int):
        stored = db.get_or_404(TradeScreenshot, screenshot_id)
        if stored.trade.user.is_admin:
            abort(404)
        return send_file(
            io.BytesIO(stored.data),
            mimetype=stored.mime,
            download_name=stored.name,
            max_age=3600,
        )

    @app.get("/sample.csv")
    def sample_csv():
        return send_from_directory(app.root_path, "sample.csv", as_attachment=True)

    @app.get("/healthz")
    def healthz():
        db.session.execute(select(func.count(User.id))).scalar_one()
        db.session.execute(select(func.count(Trade.id))).scalar_one()
        return {"status": "ok"}

    with app.app_context():
        db.create_all()
        _ensure_schema_and_admin()

    return app


def _ensure_schema_and_admin() -> None:
    """Upgrade the original single-user schema without deleting existing data."""
    columns = {column["name"] for column in inspect(db.engine).get_columns("trade")}
    if "user_id" not in columns:
        db.session.execute(
            text("ALTER TABLE trade ADD COLUMN user_id INTEGER REFERENCES app_user(id)")
        )
        db.session.commit()
    db.session.execute(
        text("CREATE INDEX IF NOT EXISTS ix_trade_user_id ON trade (user_id)")
    )
    db.session.commit()

    admin = db.session.scalar(select(User).where(User.username == "admin"))
    stored_hash = os.getenv("ADMIN_PASSWORD_HASH", "")
    stored_plain = os.getenv("ADMIN_PASSWORD", "")
    if stored_hash:
        admin_password_hash = stored_hash
    elif stored_plain:
        admin_password_hash = generate_password_hash(stored_plain)
    else:
        admin_password_hash = generate_password_hash(secrets.token_urlsafe(32))

    if admin is None:
        admin = User(
            username="admin",
            display_name="站长",
            password_hash=admin_password_hash,
            is_admin=True,
        )
        db.session.add(admin)
        db.session.flush()
    else:
        admin.is_admin = True
        if stored_hash or stored_plain:
            admin.password_hash = admin_password_hash

    db.session.execute(
        update(Trade).where(Trade.user_id.is_(None)).values(user_id=admin.id)
    )
    db.session.commit()

    legacy_trades = db.session.scalars(
        select(Trade).where(
            Trade.screenshot_data.is_not(None),
            Trade.screenshot_mime.is_not(None),
        )
    ).all()
    for trade in legacy_trades:
        if not trade.screenshots:
            trade.screenshots.append(
                TradeScreenshot(
                    sequence=1,
                    name=trade.screenshot_name or f"trade-{trade.id}",
                    mime=trade.screenshot_mime,
                    data=trade.screenshot_data,
                )
            )
        trade.screenshot_name = None
        trade.screenshot_mime = None
        trade.screenshot_data = None
    if legacy_trades:
        db.session.commit()


def _normalize_username(value: str) -> str:
    return (value or "").strip().casefold()


def _validate_registration(
    username: str, display_name: str, password: str, confirmation: str
) -> str | None:
    if username == "admin":
        return "这个用户名不可注册。"
    if not USERNAME_PATTERN.fullmatch(username):
        return "用户名需为 2–24 位中文、字母、数字或下划线。"
    if not 2 <= len(display_name) <= 40:
        return "显示名称需为 2–40 个字符。"
    if len(password) < 8:
        return "密码至少需要 8 个字符。"
    if password != confirmation:
        return "两次输入的密码不一致。"
    return None


def _is_safe_next(value: str) -> bool:
    if not value:
        return False
    parsed = urlsplit(value)
    return not parsed.scheme and not parsed.netloc and value.startswith("/")


def _owned_trade_or_404(trade_id: int, user_id: int) -> Trade:
    trade = db.get_or_404(Trade, trade_id)
    if trade.user_id != user_id:
        abort(404)
    return trade


def _trade_stats(trades: list[Trade]) -> dict:
    total_net = sum((trade.net_profit for trade in trades), Decimal("0"))
    wins = sum(1 for trade in trades if trade.net_profit > 0)
    losses = sum(1 for trade in trades if trade.net_profit < 0)
    return {
        "total_net": total_net,
        "wins": wins,
        "losses": losses,
        "count": len(trades),
        "win_rate": (wins / len(trades) * 100) if trades else 0,
    }


def _net_expression():
    return func.coalesce(
        func.sum(
            func.coalesce(Trade.profit, 0)
            + func.coalesce(Trade.commission, 0)
            + func.coalesce(Trade.swap, 0)
        ),
        0,
    )


def _ranked_users(limit: int | None = None) -> list[dict]:
    net_profit = _net_expression().label("net_profit")
    trade_count = func.count(Trade.id).label("trade_count")
    statement = (
        select(User, trade_count, net_profit)
        .outerjoin(Trade, Trade.user_id == User.id)
        .where(User.is_admin.is_(False))
        .group_by(User.id)
        .order_by(desc(net_profit), desc(trade_count), User.created_at.asc())
    )
    if limit:
        statement = statement.limit(limit)
    rows = db.session.execute(statement).all()
    return [
        {
            "rank": index,
            "user": row[0],
            "trade_count": row[1],
            "net_profit": Decimal(row[2] or 0),
        }
        for index, row in enumerate(rows, start=1)
    ]


def _community_stats() -> dict:
    return {
        "users": db.session.scalar(
            select(func.count(User.id)).where(User.is_admin.is_(False))
        )
        or 0,
        "trades": db.session.scalar(
            select(func.count(Trade.id))
            .select_from(Trade)
            .join(User)
            .where(User.is_admin.is_(False))
        )
        or 0,
        "total_net": Decimal(
            db.session.scalar(
                select(_net_expression())
                .select_from(Trade)
                .join(User)
                .where(User.is_admin.is_(False))
            )
            or 0
        ),
    }


def _populate_trade(trade: Trade, form, screenshots) -> None:
    imported_trade = trade.source == "mt5_csv"
    symbol = form.get("symbol", "").strip().upper()
    if not symbol:
        raise ValueError("交易品种不能为空。")
    symbol = symbol[:32]
    side = _normalize_side(form.get("side", ""))
    open_time = _parse_trade_open_time(form)
    close_time = _parse_trade_close_time(form)
    volume = _parse_decimal(form.get("volume", "0"), "手数")
    entry_price = _parse_optional_decimal(form.get("entry_price", ""), "入场价")
    exit_price = _parse_optional_decimal(form.get("exit_price", ""), "出场价")
    partial_close_values = (
        [] if imported_trade else _parse_partial_closes(form, total_volume=volume)
    )
    if not close_time and partial_close_values:
        fully_closed = sum(
            (value["volume"] for value in partial_close_values), Decimal("0")
        ) == volume
        recorded_close_times = [
            value["close_time"]
            for value in partial_close_values
            if value["close_time"] is not None
        ]
        if fully_closed and recorded_close_times:
            close_time = max(recorded_close_times)

    if imported_trade:
        profit = _parse_decimal(
            form.get("profit", str(trade.profit or 0)), "交易盈亏"
        )
    else:
        profit = _calculate_manual_profit(
            symbol=symbol,
            side=side,
            volume=volume,
            entry_price=entry_price,
            exit_price=exit_price,
            partial_closes=partial_close_values,
        )

    trade.symbol = symbol
    trade.side = side
    trade.open_time = open_time
    trade.close_time = close_time
    trade.volume = volume
    trade.entry_price = entry_price
    trade.exit_price = exit_price
    trade.profit = profit
    trade.commission = _parse_decimal(form.get("commission", "0"), "手续费")
    trade.swap = _parse_decimal(form.get("swap", "0"), "库存费")
    trade.notes = _compose_journal(form)
    trade.source = trade.source or "manual"
    if not imported_trade:
        trade.partial_closes = [
            TradePartialClose(
                sequence=index,
                volume=value["volume"],
                price=value["price"],
                close_time=value["close_time"],
            )
            for index, value in enumerate(partial_close_values, start=1)
        ]

    removal_ids = {
        int(value)
        for value in form.getlist("remove_screenshot_ids")
        if value.isdigit()
    }
    if removal_ids:
        trade.screenshots = [
            stored for stored in trade.screenshots if stored.id not in removal_ids
        ]

    uploaded_files = [upload for upload in screenshots if upload and upload.filename]
    if len(trade.screenshots) + len(uploaded_files) > MAX_SCREENSHOT_COUNT:
        raise ValueError(f"每笔交易最多保存 {MAX_SCREENSHOT_COUNT} 张截图。")

    stored_total = sum(len(stored.data) for stored in trade.screenshots)
    prepared_uploads = []
    for upload in uploaded_files:
        data = upload.read(MAX_SCREENSHOT_BYTES + 1)
        if upload.mimetype not in ALLOWED_IMAGE_TYPES:
            raise ValueError("截图仅支持 JPG、PNG 或 WebP。")
        if len(data) > MAX_SCREENSHOT_BYTES:
            raise ValueError("每张截图不能超过 3 MB。")
        prepared_uploads.append((upload, data))
        stored_total += len(data)
    if stored_total > MAX_SCREENSHOTS_TOTAL_BYTES:
        raise ValueError("一笔交易的全部截图合计不能超过 12 MB。")

    next_sequence = max(
        (stored.sequence or 0 for stored in trade.screenshots), default=0
    ) + 1
    for upload, data in prepared_uploads:
        trade.screenshots.append(
            TradeScreenshot(
                sequence=next_sequence,
                name=Path(upload.filename).name[:255],
                mime=upload.mimetype,
                data=data,
            )
        )
        next_sequence += 1


def _calculate_manual_profit(
    *,
    symbol: str,
    side: str,
    volume: Decimal,
    entry_price: Decimal | None,
    exit_price: Decimal | None,
    partial_closes: list[dict] | None = None,
) -> Decimal:
    if entry_price is None:
        return Decimal("0.00")

    partial_closes = partial_closes or []
    closed_volume = sum(
        (partial_close["volume"] for partial_close in partial_closes), Decimal("0")
    )
    profit = sum(
        (
            _calculate_close_leg_profit(
                symbol=symbol,
                side=side,
                entry_price=entry_price,
                close_price=partial_close["price"],
                volume=partial_close["volume"],
            )
            for partial_close in partial_closes
        ),
        Decimal("0"),
    )
    remaining_volume = volume - closed_volume
    if exit_price is not None and remaining_volume > 0:
        profit += _calculate_close_leg_profit(
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            close_price=exit_price,
            volume=remaining_volume,
        )
    return profit.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _calculate_close_leg_profit(
    *,
    symbol: str,
    side: str,
    entry_price: Decimal | None,
    close_price: Decimal,
    volume: Decimal,
) -> Decimal:
    if entry_price is None:
        return Decimal("0")
    contract_size = SYMBOL_CONTRACT_SIZES.get(symbol, Decimal("1"))
    direction = Decimal("1") if side == "BUY" else Decimal("-1")
    profit = (close_price - entry_price) * contract_size * volume * direction
    if symbol in JPY_QUOTED_SYMBOLS:
        if close_price == 0:
            raise ValueError("日元品种的出场价不能为 0。")
        profit /= close_price
    return profit


def _parse_trade_open_time(form) -> datetime:
    clock_value = (form.get("open_time_clock", "") or "").strip()
    if not clock_value:
        return _parse_datetime(form.get("open_time", ""), required=True)
    date_value = (form.get("open_date", "") or "").strip()
    if not date_value:
        date_value = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    return _parse_datetime(f"{date_value}T{clock_value}", required=True)


def _parse_trade_close_time(form) -> datetime | None:
    clock_value = (form.get("close_time_clock", "") or "").strip()
    if not clock_value:
        return _parse_datetime(form.get("close_time", ""), required=False)
    date_value = (form.get("close_date", "") or "").strip()
    if not date_value:
        date_value = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    return _parse_datetime(f"{date_value}T{clock_value}", required=True)


def _parse_partial_closes(form, *, total_volume: Decimal) -> list[dict]:
    volumes = form.getlist("partial_close_volume")
    prices = form.getlist("partial_close_price")
    times = form.getlist("partial_close_time")
    values = []
    row_count = max(len(volumes), len(prices), len(times), 0)
    for index in range(row_count):
        raw_volume = volumes[index] if index < len(volumes) else ""
        raw_price = prices[index] if index < len(prices) else ""
        raw_time = times[index] if index < len(times) else ""
        if not any((raw_volume.strip(), raw_price.strip(), raw_time.strip())):
            continue
        if not raw_volume.strip() or not raw_price.strip():
            raise ValueError(f"第 {index + 1} 次减仓需要填写减仓手数和减仓价格。")
        close_volume = _parse_decimal(raw_volume, f"第 {index + 1} 次减仓手数")
        close_price = _parse_decimal(raw_price, f"第 {index + 1} 次减仓价格")
        if close_volume <= 0:
            raise ValueError(f"第 {index + 1} 次减仓手数必须大于 0。")
        if close_price <= 0:
            raise ValueError(f"第 {index + 1} 次减仓价格必须大于 0。")
        values.append(
            {
                "volume": close_volume,
                "price": close_price,
                "close_time": _parse_datetime(raw_time, required=False),
            }
        )
    closed_volume = sum((value["volume"] for value in values), Decimal("0"))
    if closed_volume > total_volume:
        raise ValueError("全部减仓手数之和不能超过开仓总手数。")
    return values


def _partial_close_values(*, trade: Trade | None = None, form=None) -> list[dict]:
    if form is not None:
        volumes = form.getlist("partial_close_volume")
        prices = form.getlist("partial_close_price")
        times = form.getlist("partial_close_time")
        return [
            {
                "volume": volumes[index] if index < len(volumes) else "",
                "price": prices[index] if index < len(prices) else "",
                "close_time": times[index] if index < len(times) else "",
            }
            for index in range(max(len(volumes), len(prices), len(times), 0))
        ]
    if trade is None:
        return []
    return [
        {
            "volume": partial_close.volume,
            "price": partial_close.price,
            "close_time": partial_close.close_time.strftime("%Y-%m-%dT%H:%M")
            if partial_close.close_time
            else "",
        }
        for partial_close in trade.partial_closes
    ]


def _compose_journal(form) -> str:
    sections = []
    for key, label in JOURNAL_SECTIONS:
        value = form.get(key, "").strip()
        if value:
            sections.append(f"【{label}】\n{value}")
    if sections:
        return "\n\n".join(sections)[:10000]
    return form.get("notes", "").strip()[:10000]


def _journal_values(notes: str = "", form=None) -> dict[str, str]:
    if form is not None:
        return {key: form.get(key, "").strip() for key, _ in JOURNAL_SECTIONS}

    values = {key: "" for key, _ in JOURNAL_SECTIONS}
    if not notes:
        return values
    labels_to_keys = {label: key for key, label in JOURNAL_SECTIONS}
    pattern = re.compile(r"【([^】]+)】\s*\n?(.*?)(?=\n{2,}【[^】]+】|\Z)", re.S)
    matches = pattern.findall(notes)
    if not matches:
        values["extra_notes"] = notes
        return values
    for label, value in matches:
        key = labels_to_keys.get(label)
        if key:
            values[key] = value.strip()
    return values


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
    decoded = None
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            decoded = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise ValueError("无法识别 CSV 编码，请另存为 UTF-8 后重试。")
    try:
        dialect = csv.Sniffer().sniff(decoded[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(decoded), dialect=dialect)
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
    "notes": {"comment", "comments", "notes", "备注", "注释", "日志", "复盘"},
}


def _trades_from_rows(
    rows: list[dict[str, str]], *, user_id: int
) -> tuple[list[Trade], int]:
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
            get = (
                lambda name, default="": row.get(columns[name], default)
                if columns[name]
                else default
            )
            open_time_value = get("open_time")
            open_time = (
                _parse_datetime(open_time_value, required=False)
                if open_time_value
                else datetime.now(timezone.utc)
            )
            trade = Trade(
                user_id=user_id,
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
                notes=(get("notes") or "").strip()[:10000],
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
    create_app().run(
        host="0.0.0.0", port=int(os.getenv("PORT", "5000")), debug=True
    )

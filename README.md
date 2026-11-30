# 交易者公开日志

多人交易记录与复盘社区。每位用户都可以注册、登录、录入或导入自己的交易，上传截图，维护逐笔日志，并在公开主页和净盈亏排行榜中展示长期表现。

## 功能

- 用户注册、登录和独立交易数据
- 个人净盈亏、胜率、交易数统计
- 公开交易者主页与净盈亏排行榜
- 手动录入交易、逐笔复盘日志和交易截图
- MT5 CSV 批量导入，数据自动归属当前用户
- PostgreSQL 持久存储交易、账号和截图
- 从旧版单用户数据库自动无损升级

## 本地运行

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
$env:SECRET_KEY = "local-secret"
$env:ADMIN_PASSWORD = "change-me"
.venv\Scripts\python app.py
```

访问 `http://127.0.0.1:5000`。健康检查地址为 `/healthz`。

## 账号

- 所有人都可以在 `/register` 注册。
- 首次启动会创建用户名为 `admin` 的站长账号，密码取自 `ADMIN_PASSWORD` 或 `ADMIN_PASSWORD_HASH`。
- 旧版已有交易会自动归到站长账号，不会清空或重建数据库。

## 数据持久化

- 用户、交易、日志和截图都存入 PostgreSQL。
- 截图以数据库二进制数据保存，不依赖 Render 的临时文件系统。
- Render 免费 PostgreSQL 会在创建 30 天后到期。长期使用必须升级数据库或迁移到长期可用的外部 PostgreSQL。

## Render 环境变量

- `SECRET_KEY`：由 Render 自动生成。
- `ADMIN_PASSWORD`：部署时填写，仅用于初始化/更新站长账号密码，不写入 Git 仓库。
- `DATABASE_URL`：由 Render Postgres 自动注入。

## 测试

```powershell
.venv\Scripts\python -m pytest -q
```

测试覆盖注册登录、用户数据隔离、交易日志、排行榜、CSV 导入和旧数据库升级。

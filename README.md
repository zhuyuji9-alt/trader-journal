# 交易员成长档案

公开展示真实净盈亏的个人交易日志。管理员可手动录入交易、上传交易截图，或批量导入 MT5 CSV。

## 本地运行

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
$env:SECRET_KEY = "local-secret"
$env:ADMIN_PASSWORD = "change-me"
.venv\Scripts\python app.py
```

访问 `http://127.0.0.1:5000`。健康检查为 `/healthz`。

## 数据持久化

- 交易数据和截图都存入 PostgreSQL；截图不依赖 Render 的临时文件系统。
- `render.yaml` 会创建 Render Postgres 并自动连接。
- Render 免费 PostgreSQL 会在创建 30 天后到期。长期使用必须升级为付费 PostgreSQL，或更换为长期可用的外部 PostgreSQL。

## 部署变量

- `SECRET_KEY`：由 Render 自动生成。
- `ADMIN_PASSWORD`：部署时由管理员填写，不写入 Git 仓库。
- `DATABASE_URL`：由 Render Postgres 自动注入。

## MT5 CSV

系统会自动识别常见中英文列名。至少需要 `Symbol` 和 `Profit`；推荐使用仓库中的 `sample.csv` 表头。真实券商导出的列名如果不同，可在拿到样本后继续扩展映射。

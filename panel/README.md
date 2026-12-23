# 直播聚合管理面板

线上地址：https://panel.your-domain.example （密码为 Worker Secret `PANEL_PASSWORD`，不在仓库里）
能改：拉黑频道、拉黑分组、置顶分组顺序。保存后次日凌晨聚合任务读取 /config 生效，不是实时。

## 部署（本地 wrangler）

本账号 workers.dev 域名被 CF 账号层限制（Error 1101、Workers Builds 被拒），面板必须绑自定义域名，
`wrangler.toml` 已配置 `panel.your-domain.example` 和 KV 绑定 `PANEL_KV`，不要改回 workers.dev。

```
cd panel
npm install wrangler --include=optional --registry=https://registry.npmmirror.com
npx wrangler login   # 首次，浏览器授权
npx wrangler deploy
```

桌面 `面板部署.bat` 即以上流程。重设密码：`npx wrangler secret put PANEL_PASSWORD`。
KV 命名空间 tvbox-panel-kv 已创建，id 写在 wrangler.toml 里。

# 直播聚合管理面板部署（一次性，约5分钟）

1. 打开 Cloudflare 控制台 -> Workers 和 Pages -> 创建 -> Worker，名字填 tvbox-panel，部署后点「编辑代码」，全选删除，粘贴本目录 worker.js 全部内容，部署。
2. 回到该 Worker -> 设置 -> 绑定 -> 添加 KV 命名空间：变量名填 PANEL_KV，新建一个命名空间（如 tvbox-panel-kv）绑定。
3. 设置 -> 变量和机密 -> 添加机密：名称 PANEL_PASSWORD，值填你自己定的面板密码（不要发给任何人，包括 Muse）。
4. 打开 Worker 的 workers.dev 地址，就是面板；把地址发给 Muse，Muse 把 /config 地址写入仓库 panel_url.txt，次日聚合开始按面板设置生效。

面板能改：拉黑频道、拉黑分组、置顶分组顺序。改完次日凌晨生效，不是实时。

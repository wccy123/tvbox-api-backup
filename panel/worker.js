// TVBox 直播聚合管理面板（Cloudflare Worker）
// 部署：Workers 创建 -> 粘贴本文件 -> 绑定 KV 命名空间(变量名 PANEL_KV)
//       -> 设置 Secret: PANEL_PASSWORD（你自己的面板密码）
// 接口：GET /            面板页面
//       GET /config      公开读取配置（聚合任务用，无密码）
//       POST /config     保存配置（请求头 x-password 必须等于 PANEL_PASSWORD）
const HTML = `<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>直播聚合管理</title>
<style>body{font-family:sans-serif;margin:20px;max-width:720px}
textarea{width:100%;height:110px;font-size:15px}input{font-size:16px;padding:6px}
button{font-size:16px;padding:8px 22px;margin-top:10px}label{display:block;margin-top:16px;font-weight:bold}
p{color:#555}</style></head><body>
<h2>直播聚合管理</h2>
<p>修改后点保存，次日凌晨聚合时生效。状态页：<a id="agg" href="#">agg.html</a></p>
<label>面板密码</label><input id="pw" type="password" style="width:60%">
<label>拉黑频道（每行一个频道名，精确匹配）</label><textarea id="bn"></textarea>
<label>拉黑分组（每行一个分组名，包含即拉黑）</label><textarea id="bg"></textarea>
<label>置顶分组（每行一个，按顺序排在最前）</label><textarea id="pin"></textarea>
<br><button onclick="save()">保存</button> <span id="msg"></span>
<script>
document.getElementById('agg').href='https://'+location.hostname.replace(/^panel\./,'')+'/agg.html';
fetch('/config').then(r=>r.json()).then(c=>{
  bn.value=(c.blacklist_names||[]).join('\\n');
  bg.value=(c.blacklist_groups||[]).join('\\n');
  pin.value=(c.pinned_groups||[]).join('\\n');
});
async function save(){
  const body={blacklist_names:bn.value.split('\\n').map(s=>s.trim()).filter(Boolean),
    blacklist_groups:bg.value.split('\\n').map(s=>s.trim()).filter(Boolean),
    pinned_groups:pin.value.split('\\n').map(s=>s.trim()).filter(Boolean)};
  const r=await fetch('/config',{method:'POST',
    headers:{'content-type':'application/json','x-password':pw.value},
    body:JSON.stringify(body)});
  msg.textContent=r.ok?'已保存，次日聚合生效':'保存失败：密码不对或未绑定KV';
}
</script></body></html>`;

export default {
  async fetch(req, env) {
    try { return await handle(req, env); }
    catch (e) { return new Response(String(e && e.stack || e), {status: 500}); }
  }
};
async function handle(req, env) {
    const url = new URL(req.url);
    if (url.pathname === '/config' && req.method === 'GET') {
      const raw = env.PANEL_KV ? await env.PANEL_KV.get('config') : null;
      return new Response(raw || '{}', {
        headers: { 'content-type': 'application/json',
                   'access-control-allow-origin': '*' } });
    }
    if (url.pathname === '/config' && req.method === 'POST') {
      if (!env.PANEL_PASSWORD || req.headers.get('x-password') !== env.PANEL_PASSWORD)
        return new Response('unauthorized', { status: 401 });
      if (!env.PANEL_KV) return new Response('no kv', { status: 500 });
      const body = await req.text();
      JSON.parse(body); // 校验 JSON
      await env.PANEL_KV.put('config', body);
      return new Response('ok');
    }
    return new Response(HTML, { headers: { 'content-type': 'text/html;charset=utf-8' } });
  }

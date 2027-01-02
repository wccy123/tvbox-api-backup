// TVBox 直播聚合管理面板（Cloudflare Worker）
// 部署：本地 wrangler（panel/wrangler.local.toml，不进仓库）
// 绑定：KV 命名空间 PANEL_KV；Secret: PANEL_PASSWORD、ADULT_UPLOAD_KEY
// 接口：GET  /              面板页面（概览/频道/成人专区/聚合/状态）
//       GET  /api/overview  清单统计（总条数/分组/频道/聚合元信息，只读）
//       GET  /config        公开读取配置（聚合任务用，无密码）
//       POST /config        保存配置（x-password 必须等于 PANEL_PASSWORD）
//       GET  /adult?token=  成人专区清单（令牌校验）
//       POST /adult-upload  聚合上传成人清单（x-upload-key 校验）
//       POST /adult-token   查看/更换令牌（x-password 校验）
//       GET  /agg.m3u?token= 动态聚合清单（/agg 亦可；令牌校验，开关开时拼精选组）
//       POST /adult-switch  成人组显隐开关（x-password 校验，开后 3 小时自动关）
//       POST /extra-upload  聚合上传追加组清单（x-upload-key 校验，KV extra_m3u）
//       GET  /boxdyn.json?token= 动态点播配置（令牌校验，开关开时注入精选站，站址只存 KV adult_sites）
const PAGES = 'https://tvbox-api-backup-3gj.pages.dev';

const HTML = `<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>TVBox 管理面板</title>
<style>
*{box-sizing:border-box}body{font-family:sans-serif;margin:0;background:#f4f5f7;color:#222}
header{background:#1f3a5f;color:#fff;padding:14px 18px}header h2{margin:0;font-size:20px}
header p{margin:4px 0 0;font-size:13px;opacity:.85}
nav{display:flex;gap:6px;padding:10px 14px 0;flex-wrap:wrap}
nav button{border:1px solid #c9d2de;background:#fff;border-radius:16px;padding:6px 14px;font-size:15px}
nav button.on{background:#1f3a5f;color:#fff;border-color:#1f3a5f}
main{padding:14px;max-width:860px;margin:auto}
section{display:none;background:#fff;border-radius:10px;padding:16px;margin-bottom:14px}
section.on{display:block}
.cards{display:flex;gap:10px;flex-wrap:wrap}
.card{flex:1 1 140px;background:#eef3f9;border-radius:8px;padding:12px;text-align:center}
.card b{font-size:26px;display:block;color:#1f3a5f}.card span{font-size:13px;color:#555}
.bar{display:flex;align-items:center;gap:8px;margin:5px 0;font-size:14px}
.bar .n{width:92px;text-align:right;flex:none}
.bar .t{flex:1;background:#e6ebf2;border-radius:4px;height:16px}
.bar .f{background:#3a6ea5;height:16px;border-radius:4px;min-width:2px}
.bar .c{width:44px;flex:none;color:#555}
input,textarea,select{font-size:16px;padding:7px;width:100%;margin:4px 0 10px}
textarea{height:100px}label{font-weight:bold;display:block;margin-top:10px}
button.act{font-size:16px;padding:8px 22px;background:#1f3a5f;color:#fff;border:0;border-radius:6px}
button.sm{font-size:13px;padding:3px 10px;border:1px solid #c0392b;color:#c0392b;background:#fff;border-radius:12px;flex:none}
button.sm.undo{border-color:#3a6ea5;color:#3a6ea5}
.row{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid #eee;font-size:15px}
.row small{color:#888}.muted{color:#666;font-size:14px;line-height:1.7}
#msg{color:#1a7f37;font-weight:bold}.warn{color:#c0392b}
.pwbar{background:#fff8e1;border:1px solid #e6cf8a;border-radius:10px;padding:10px 16px;margin-bottom:14px}
.pwbar input{width:60%;display:inline-block;margin:0}
code{word-break:break-all;background:#f0f0f0;padding:2px 5px;border-radius:4px}
.tgl{position:relative;width:52px;height:28px;flex:none;border:0;border-radius:14px;background:#c0392b;cursor:pointer;transition:.2s}
.tgl:after{content:'';position:absolute;top:3px;left:3px;width:22px;height:22px;border-radius:50%;background:#fff;transition:.2s}
.tgl.on{background:#1a7f37}.tgl.on:after{left:27px}
.st{font-size:12px;width:34px;flex:none;text-align:center}
.log{font-size:13px;color:#444;line-height:1.9;white-space:pre-wrap}
</style></head><body>
<header><h2>TVBox 管理面板</h2><p id="sub">加载中…</p></header>
<nav>
<button data-t="ov" class="on">概览</button><button data-t="ch">频道管理</button>
<button data-t="gr">分组管理</button><button data-t="ad">成人专区</button>
<button data-t="ag">聚合控制</button><button data-t="st">状态日志</button>
</nav>
<main>
<div class="pwbar">面板密码（写操作需要）：<input id="pw" type="password" placeholder="输入后可保存/拉黑/换令牌"></div>

<section id="ov" class="on"><div class="cards" id="cards"></div>
<h3>分组条数</h3><div id="bars"></div></section>

<section id="ch"><p class="muted">开关<b style="color:#1a7f37">绿=显示</b>，<b style="color:#c0392b">红=拉黑</b>。
拉黑对动态聚合链接<b>即时生效</b>，电视刷新直播即变；静态备用清单次日聚合生效。</p>
<input id="q" placeholder="搜索频道名，如 CCTV、河南、半岛">
<select id="gsel"><option value="">全部分组</option></select>
<div class="muted" id="chcount"></div><div id="chlist"></div>
<h3>批量编辑（保存后动态链接即时生效）</h3>
<label>拉黑频道（每行一个，精确匹配）</label><textarea id="bn"></textarea>
<button class="act" onclick="save()">保存</button> <span id="msg"></span>
</section>

<section id="gr"><p class="muted">分组开关<b style="color:#1a7f37">绿=显示</b>，<b style="color:#c0392b">红=整组拉黑</b>，动态链接即时生效。</p>
<div id="grlist"></div>
<h3>置顶分组（次日聚合生效）</h3>
<label>每行一个，按顺序排最前</label><textarea id="pin"></textarea>
<label>拉黑分组（每行一个，包含即拉黑）</label><textarea id="bg"></textarea>
<button class="act" onclick="save()">保存</button> <span id="msg2"></span>
</section>

<section id="ad"><p class="muted">成人专区默认隐藏。电视填带令牌的<b>动态聚合链接</b>（普通台照常看），
在这里打开开关，刷新电视直播后成人组以「国外-精选」出现，另有日本「国外-精选2」/韩国「国外-精选3」/电影「国外-精选4」
（与主清单去重后的补集，探活存活才入组）；打开后 3 小时自动隐藏。一个总开关控制全部。当前成人频道数：<b id="adcount">-</b>，
追加组：<b id="excount">-</b></p>
<p class="muted" id="swstate">开关状态加载中…</p>
<button class="act" onclick="sw(true)">打开显示（3 小时）</button>
<button class="act" onclick="sw(false)" style="background:#c0392b">立即隐藏</button>
<p class="muted">链接（需面板密码查看）：</p>
<button class="act" onclick="token(false)">查看链接</button>
<button class="act" onclick="token(true)" style="background:#c0392b">更换令牌</button>
<p id="tok" class="muted"></p>
<p class="muted">更换令牌后旧链接立即失效，新链接重新填电视。原成人专用链接（/adult）仍可用。</p></section>

<section id="ag"><div class="muted" id="aginfo">加载中…</div>
<p class="muted">手动触发云端聚合：打开 GitHub 仓库 Actions 页，选「每日更新接口」→ Run workflow。
面板内一键触发需要 GitHub 令牌（fine-grained token，只给该仓库 Actions 写权限），
令牌存 Worker Secret 不进仓库；提供后可加按钮。</p>
<p class="muted">本地聚合（河南电信视角，质量最好）：双击桌面 <b>tvbox本地聚合.bat</b>，
约 4 分钟，自动推送并开启 36 小时保护，期间云端不覆盖。</p></section>

<section id="st"><div class="muted" id="stinfo">加载中…</div>
<h3>面板操作日志</h3><div class="log" id="loglist">暂无</div>
<p class="muted">详细状态页：<a id="agg" href="#">agg.html</a>（分组与频道检索，只读）</p></section>
</main>
<script>
var DATA=null,CFG={blacklist_names:[],blacklist_groups:[],pinned_groups:[]};
document.querySelectorAll('nav button').forEach(function(b){b.onclick=function(){
 document.querySelectorAll('nav button').forEach(function(x){x.classList.remove('on')});
 document.querySelectorAll('section').forEach(function(x){x.classList.remove('on')});
 b.classList.add('on');document.getElementById(b.dataset.t).classList.add('on');};});
document.getElementById('agg').href='https://'+location.hostname.replace(/^panel\\./,'')+'/agg.html';
function fmt(ts){if(!ts)return '-';var d=new Date(ts*1000);
 return d.getFullYear()+'-'+(d.getMonth()+1)+'-'+d.getDate()+' '+
 ('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2);}
fetch('/config').then(function(r){return r.json()}).then(function(c){
 CFG=c;bn.value=(c.blacklist_names||[]).join('\\n');
 bg.value=(c.blacklist_groups||[]).join('\\n');
 pin.value=(c.pinned_groups||[]).join('\\n');});
fetch('/api/overview').then(function(r){return r.json()}).then(function(d){
 DATA=d;var m=d.meta||{};
 sub.textContent='清单 '+d.total+' 条 · '+(m.origin==='local'?'本地版（河南电信测活）':'云端版')+
  ' · 生成于 '+fmt(m.generated_at_ts);
 cards.innerHTML='<div class="card"><b>'+d.total+'</b><span>清单总条数</span></div>'+
  '<div class="card"><b>'+d.groups.length+'</b><span>分组数</span></div>'+
  '<div class="card"><b>'+d.adult_count+'</b><span>成人专区频道</span></div>'+
  '<div class="card"><b>'+(m.origin==='local'?'本地':'云端')+'</b><span>当前来源</span></div>';
 var mx=Math.max.apply(null,d.groups.map(function(g){return g.count}));
 bars.innerHTML=d.groups.map(function(g){
  return '<div class="bar"><span class="n">'+g.name+'</span><span class="t"><span class="f" style="display:block;width:'+
  Math.round(g.count/mx*100)+'%"></span></span><span class="c">'+g.count+'</span></div>';}).join('');
 gsel.innerHTML='<option value="">全部分组</option>'+d.groups.map(function(g){
  return '<option>'+g.name+'</option>';}).join('');
 adcount.textContent=d.adult_count;showSw(d.adult_switch);
 excount.textContent=Object.keys(d.extra_groups||{}).map(function(k){
  return k+' '+d.extra_groups[k]+'条';}).join('、')||'暂无存活';
 var p=d.protection;
 aginfo.innerHTML='云端定时聚合：每天 00:05（北京时间）<br>36 小时本地保护：'+
  (p.active?('<b>生效中</b>，至 '+fmt(p.until)+'，期间云端不覆盖本地版'):'未生效，云端版将正常更新')+
  '<br>最后聚合：'+fmt(m.generated_at_ts)+'（'+(m.origin==='local'?'本地':'云端')+'，'+d.total+' 条）';
 stinfo.innerHTML='最近聚合结果：'+d.total+' 条 / '+d.groups.length+' 组，来源 '+
  (m.origin==='local'?'本地（河南电信）':'云端')+'，生成于 '+fmt(m.generated_at_ts)+
  '<br>源头健康：清单只保留分段测活通过的线路；分组条数见概览，某组骤减说明该源头出问题'+
  '<br>成人专区：'+d.adult_count+' 个频道（令牌保护，不在主清单）';
 renderCh();renderGr();
 loglist.textContent=(d.log&&d.log.length)?d.log.join('\\n'):'暂无';
}).catch(function(e){sub.textContent='概览加载失败：'+e;});
function renderCh(){
 if(!DATA)return;var kw=q.value.trim().toLowerCase(),g=gsel.value;
 var list=DATA.channels.filter(function(c){
  return (!g||c.group===g)&&(!kw||c.name.toLowerCase().indexOf(kw)>=0);});
 chcount.textContent='共 '+list.length+' 条'+(list.length>200?'（只显示前 200 条，缩小搜索范围）':'');
 chlist.innerHTML=list.slice(0,200).map(function(c){
  var banned=(CFG.blacklist_names||[]).indexOf(c.name)>=0;
  return '<div class="row"><span>'+c.name+' <small>'+c.group+'</small></span>'+
  '<span class="st" style="color:'+(banned?'#c0392b':'#1a7f37')+'">'+(banned?'拉黑':'显示')+'</span>'+
  '<button class="tgl'+(banned?'':' on')+'" title="绿=显示 红=拉黑" onclick="ban(\\''+
  c.name.replace(/'/g,"")+'\\','+(!banned)+')"></button></div>';}).join('');
}
q.oninput=renderCh;gsel.onchange=renderCh;
function renderGr(){
 if(!DATA)return;
 grlist.innerHTML=DATA.groups.map(function(g){
  var banned=(CFG.blacklist_groups||[]).indexOf(g.name)>=0;
  return '<div class="row"><span>'+g.name+' <small>'+g.count+' 条</small></span>'+
  '<span class="st" style="color:'+(banned?'#c0392b':'#1a7f37')+'">'+(banned?'拉黑':'显示')+'</span>'+
  '<button class="tgl'+(banned?'':' on')+'" onclick="banGroup(\\''+g.name+'\\','+(!banned)+')"></button></div>';
 }).join('');
}
function banGroup(name,on){
 if(!pw.value){alert('先在上方输入面板密码');return;}
 var arr=(CFG.blacklist_groups||[]).slice();
 if(on&&arr.indexOf(name)<0)arr.push(name);
 if(!on)arr=arr.filter(function(x){return x!==name});
 CFG.blacklist_groups=arr;bg.value=arr.join('\\n');save(true);
}
function ban(name,on){
 if(!pw.value){alert('先在上方输入面板密码');return;}
 var arr=(CFG.blacklist_names||[]).slice();
 if(on&&arr.indexOf(name)<0)arr.push(name);
 if(!on)arr=arr.filter(function(x){return x!==name});
 CFG.blacklist_names=arr;bn.value=arr.join('\\n');save(true);
}
async function save(silent){
 const body={blacklist_names:bn.value.split('\\n').map(function(s){return s.trim()}).filter(Boolean),
  blacklist_groups:bg.value.split('\\n').map(function(s){return s.trim()}).filter(Boolean),
  pinned_groups:pin.value.split('\\n').map(function(s){return s.trim()}).filter(Boolean)};
 const r=await fetch('/config',{method:'POST',
  headers:{'content-type':'application/json','x-password':pw.value},
  body:JSON.stringify(body)});
 if(r.ok){CFG=body;msg.textContent='已保存，动态链接即时生效';msg2.textContent=msg.textContent;renderCh();renderGr();}
 else{msg.innerHTML='<span class="warn">保存失败：密码不对</span>';msg2.innerHTML=msg.innerHTML;}
}
function showSw(s){
 if(!s||!s.on){swstate.innerHTML='开关：<b>已隐藏</b>（动态清单里没有成人组）';return;}
 var left=Math.max(0,Math.round((s.until-Date.now()/1000)/60));
 swstate.innerHTML='开关：<b>显示中</b>，约 '+left+' 分钟后自动隐藏（'+fmt(s.until)+'）';
}
async function sw(on){
 if(!pw.value){alert('先在上方输入面板密码');return;}
 const r=await fetch('/adult-switch',{method:'POST',
  headers:{'content-type':'application/json','x-password':pw.value},
  body:JSON.stringify({on:on})});
 if(!r.ok){swstate.innerHTML='<span class="warn">失败：密码不对</span>';return;}
 showSw(await r.json());
}
async function token(rotate){
 if(rotate&&!confirm('更换后旧链接立即失效，确定？'))return;
 const r=await fetch('/adult-token',{method:'POST',
  headers:{'content-type':'application/json','x-password':pw.value},
  body:JSON.stringify({rotate:rotate})});
 if(!r.ok){tok.innerHTML='<span class="warn">失败：密码不对</span>';return;}
 const t=await r.text();
 tok.innerHTML='动态聚合链接（电视填这个，一次填好）：<code>'+location.origin+'/agg.m3u?token='+t+'</code><br>'+
  '成人专用链接：<code>'+location.origin+'/adult?token='+t+'</code><br>'+
  '动态点播链接（电视点播填这个）：<code>'+location.origin+'/boxdyn.json?token='+t+'</code>';
}
</script></body></html>`;

export default {
  async fetch(req, env) {
    try { return await handle(req, env); }
    catch (e) { return new Response(String(e && e.stack || e), { status: 500 }); }
  }
};

function auth(req, env) {
  return env.PANEL_PASSWORD && req.headers.get('x-password') === env.PANEL_PASSWORD;
}

async function overview(env) {
  const [metaR, m3uR] = await Promise.all([
    fetch(PAGES + '/agg_meta.json', { cf: { cacheTtl: 300 } }),
    fetch(PAGES + '/live_agg.m3u', { cf: { cacheTtl: 300 } }),
  ]);
  let meta = {};
  try { meta = await metaR.json(); } catch (e) {}
  const text = await m3uR.text();
  const groups = new Map(); const channels = [];
  for (const line of text.split('\n')) {
    if (!line.startsWith('#EXTINF')) continue;
    const gm = line.match(/group-title="([^"]*)"/);
    const group = gm ? gm[1] : '未分组';
    const name = line.slice(line.lastIndexOf(',') + 1).trim();
    groups.set(group, (groups.get(group) || 0) + 1);
    channels.push({ name, group });
  }
  let adult = 0; const extraGroups = {};
  if (env.PANEL_KV) {
    const am = await env.PANEL_KV.get('adult_m3u');
    if (am) adult = (am.match(/#EXTINF/g) || []).length;
    const em = await env.PANEL_KV.get('extra_m3u');
    if (em) for (const line of em.split('\n')) {
      if (!line.startsWith('#EXTINF')) continue;
      const gm = line.match(/group-title="([^"]*)"/);
      const g = gm ? gm[1] : '未分组';
      extraGroups[g] = (extraGroups[g] || 0) + 1;
    }
  }
  const until = meta.generated_at_ts ? meta.generated_at_ts + 36 * 3600 : 0;
  return {
    total: channels.length, meta,
    groups: [...groups].map(([name, count]) => ({ name, count })),
    channels, adult_count: adult,
    protection: { active: meta.origin === 'local' && until > Date.now() / 1000, until },
    adult_switch: await adultSwitch(env), extra_groups: extraGroups,
    log: env.PANEL_KV ? JSON.parse((await env.PANEL_KV.get('panel_log')) || '[]') : [],
  };
}

// 成人组显隐开关：KV adult_switch = {on, until}；过期自动关并回写
async function adultSwitch(env) {
  if (!env.PANEL_KV) return { on: false, until: 0 };
  let st = { on: false, until: 0 };
  try { st = JSON.parse(await env.PANEL_KV.get('adult_switch')) || st; } catch (e) {}
  if (st.on && (!st.until || st.until <= Date.now() / 1000)) {
    st = { on: false, until: 0 };
    await env.PANEL_KV.put('adult_switch', JSON.stringify(st));
  }
  return st;
}

async function logAction(env, msg) {
  if (!env.PANEL_KV) return;
  try {
    const log = JSON.parse((await env.PANEL_KV.get('panel_log')) || '[]');
    const d = new Date(Date.now() + 8 * 3600e3);
    const ts = d.toISOString().slice(5, 16).replace('T', ' ');
    log.unshift(ts + ' ' + msg);
    await env.PANEL_KV.put('panel_log', JSON.stringify(log.slice(0, 50)));
  } catch (e) {}
}

async function handle(req, env) {
  const url = new URL(req.url);
  if (url.pathname === '/api/overview' && req.method === 'GET') {
    return new Response(JSON.stringify(await overview(env)), {
      headers: { 'content-type': 'application/json;charset=utf-8',
                 'access-control-allow-origin': '*' } });
  }
  if (url.pathname === '/config' && req.method === 'GET') {
    const raw = env.PANEL_KV ? await env.PANEL_KV.get('config') : null;
    return new Response(raw || '{}', {
      headers: { 'content-type': 'application/json',
                 'access-control-allow-origin': '*' } });
  }
  if (url.pathname === '/config' && req.method === 'POST') {
    if (!auth(req, env)) return new Response('unauthorized', { status: 401 });
    if (!env.PANEL_KV) return new Response('no kv', { status: 500 });
    const body = await req.text();
    JSON.parse(body);
    await env.PANEL_KV.put('config', body);
    await logAction(env, '保存拉黑/置顶配置（动态链接即时生效）');
    return new Response('ok');
  }
  if (url.pathname === '/adult' && req.method === 'GET') {
    const t = env.PANEL_KV ? await env.PANEL_KV.get('adult_token') : null;
    if (!t || url.searchParams.get('token') !== t)
      return new Response('forbidden', { status: 403 });
    const m3u = await env.PANEL_KV.get('adult_m3u');
    if (!m3u) return new Response('empty', { status: 404 });
    return new Response(m3u, { headers: { 'content-type': 'application/vnd.apple.mpegurl' } });
  }
  if (url.pathname === '/adult-upload' && req.method === 'POST') {
    if (!env.ADULT_UPLOAD_KEY || req.headers.get('x-upload-key') !== env.ADULT_UPLOAD_KEY)
      return new Response('unauthorized', { status: 401 });
    if (!env.PANEL_KV) return new Response('no kv', { status: 500 });
    const body = await req.text();
    if (!body.startsWith('#EXTM3U')) return new Response('bad', { status: 400 });
    await env.PANEL_KV.put('adult_m3u', body);
    return new Response('ok');
  }
  if ((url.pathname === '/agg' || url.pathname === '/agg.m3u') && req.method === 'GET') {
    const t = env.PANEL_KV ? await env.PANEL_KV.get('adult_token') : null;
    if (!t || url.searchParams.get('token') !== t)
      return new Response('forbidden', { status: 403 });
    const mainR = await fetch(PAGES + '/live_agg.m3u', { cf: { cacheTtl: 300 } });
    let body = await mainR.text();
    const st = await adultSwitch(env);
    if (st.on) {
      const am = await env.PANEL_KV.get('adult_m3u');
      if (am) {
        const lines = am.split('\n').filter(l => l && !l.startsWith('#EXTM3U'))
          .map(l => l.startsWith('#EXTINF')
            ? (l.includes('group-title=')
                ? l.replace(/group-title="[^"]*"/, 'group-title="国外-精选"')
                : l.replace('#EXTINF:-1', '#EXTINF:-1 group-title="国外-精选"'))
            : l);
        if (!body.endsWith('\n')) body += '\n';
        body += lines.join('\n') + '\n';
      }
      const em = await env.PANEL_KV.get('extra_m3u');
      if (em) {
        const elines = em.split('\n').filter(l => l && !l.startsWith('#EXTM3U'));
        if (!body.endsWith('\n')) body += '\n';
        body += elines.join('\n') + '\n';
      }
    }
    // 拉黑即时过滤：面板拨开关，电视刷新即变，不等每日聚合
    let cfg = {};
    try { cfg = JSON.parse((await env.PANEL_KV.get('config')) || '{}'); } catch (e) {}
    const bn = new Set(cfg.blacklist_names || []);
    const bg = cfg.blacklist_groups || [];
    if (bn.size || bg.length) {
      const out = []; let skip = false;
      for (const line of body.split('\n')) {
        if (line.startsWith('#EXTINF')) {
          const gm = line.match(/group-title="([^"]*)"/);
          const group = gm ? gm[1] : '';
          const name = line.slice(line.lastIndexOf(',') + 1).trim();
          skip = bn.has(name) || bg.some(g => g && group.includes(g));
          if (!skip) out.push(line);
        } else if (line.startsWith('#')) {
          if (!skip || line.startsWith('#EXTM3U')) out.push(line);
        } else if (line.trim()) {
          if (!skip) out.push(line);
          skip = false;
        }
      }
      body = out.join('\n');
    }
    return new Response(body, { headers: {
      'content-type': 'audio/x-mpegurl',
      'cache-control': 'no-store' } });
  }
  if (url.pathname === '/boxdyn.json' && req.method === 'GET') {
    const t = env.PANEL_KV ? await env.PANEL_KV.get('adult_token') : null;
    if (!t || url.searchParams.get('token') !== t)
      return new Response('forbidden', { status: 403 });
    const boxR = await fetch(PAGES + '/box.json', { cf: { cacheTtl: 300 } });
    let box;
    try { box = await boxR.json(); } catch (e) { return new Response('box fetch fail', { status: 502 }); }
    const st = await adultSwitch(env);
    if (st.on) {
      let extra = [];
      try { extra = JSON.parse((await env.PANEL_KV.get('adult_sites')) || '[]'); } catch (e) {}
      if (Array.isArray(extra) && extra.length) {
        box.sites = (box.sites || []).concat(extra);
      }
    }
    return new Response(JSON.stringify(box), { headers: {
      'content-type': 'application/json;charset=utf-8',
      'cache-control': 'no-store' } });
  }
  if (url.pathname === '/adult-switch' && req.method === 'POST') {
    if (!auth(req, env)) return new Response('unauthorized', { status: 401 });
    if (!env.PANEL_KV) return new Response('no kv', { status: 500 });
    let on = false;
    try { on = !!(await req.json()).on; } catch (e) {}
    const st = { on, until: on ? Math.floor(Date.now() / 1000) + 3 * 3600 : 0 };
    await env.PANEL_KV.put('adult_switch', JSON.stringify(st));
    await logAction(env, on ? '打开成人/追加组显示（3 小时自动关）' : '关闭成人/追加组显示');
    return new Response(JSON.stringify(st), {
      headers: { 'content-type': 'application/json' } });
  }
  if (url.pathname === '/extra-upload' && req.method === 'POST') {
    if (!env.ADULT_UPLOAD_KEY || req.headers.get('x-upload-key') !== env.ADULT_UPLOAD_KEY)
      return new Response('unauthorized', { status: 401 });
    if (!env.PANEL_KV) return new Response('no kv', { status: 500 });
    const body = await req.text();
    if (!body.startsWith('#EXTM3U')) return new Response('bad', { status: 400 });
    await env.PANEL_KV.put('extra_m3u', body);
    return new Response('ok');
  }
  if (url.pathname === '/adult-token' && req.method === 'POST') {
    if (!auth(req, env)) return new Response('unauthorized', { status: 401 });
    if (!env.PANEL_KV) return new Response('no kv', { status: 500 });
    let rotate = false;
    try { rotate = !!(await req.json()).rotate; } catch (e) {}
    let t = await env.PANEL_KV.get('adult_token');
    if (!t || rotate) {
      const b = new Uint8Array(24); crypto.getRandomValues(b);
      t = [...b].map(x => x.toString(16).padStart(2, '0')).join('');
      await env.PANEL_KV.put('adult_token', t);
      if (rotate) await logAction(env, '更换令牌（旧链接失效）');
    }
    return new Response(t);
  }
  return new Response(HTML, { headers: { 'content-type': 'text/html;charset=utf-8' } });
}

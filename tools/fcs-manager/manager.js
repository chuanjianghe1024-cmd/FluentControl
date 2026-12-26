'use strict';
const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2); };
function el(tag, content, cls) {
    const n = document.createElement(tag);
    n.textContent = content;
    if (cls) n.className = cls;
    return n;
}

let token = location.hash.slice(1);
history.replaceState(null, '', location.pathname);
let host = null, selected = null, pluginItems = [], working = false;
let snapshot = null, reachable = false, view = 'link', focusKey = '', editing = null;
let refreshNumber = 0, polling = false;
let pendingControl = null, parentOrder = [];
const expandedOff = new Set(), resources = new Map();
const inventories = new Map(), health = new Map();
let scripts = null;
const statusText = {online:'在线', offline:'待读数 / 离线', unknown:'状态未知'};
const usbAvailable = d => Boolean(host?.capabilities.usbManagement && d?.usbPort && d.transport !== 'adapter' && d.adapterKind !== 'gateway');
function controls() {
    for (const id of ['scan','refresh','scripts','add-node','disconnect','edit-label','load-sensors','read-health','load-scripts'])
        $(id).disabled = !host || working || (!reachable && !['refresh','disconnect'].includes(id));
    $('recover').disabled = !host?.capabilities.recovery || !reachable || working;
    $('remove-node').disabled = !host?.capabilities.nodeConfiguration || !reachable || working || !selected || selected.transport==='adapter';
    $('add-node').hidden = !host?.capabilities.nodeConfiguration;
    $('disconnect').hidden = !host;
    $('edit-control').disabled = !reachable || working || pendingControl!==null;
    for (const b of document.querySelectorAll('.manage-device')) b.disabled = !reachable || working;
    for (const b of document.querySelectorAll('.node')) b.disabled = working;
}

function disconnect() {
    refreshNumber++;
    token = ''; host = null; snapshot = null; reachable = false; selected = null;
    pluginItems = []; scripts = null; editing = null; focusKey = ''; view = 'link';
    pendingControl=null;
    parentOrder=[];
    $('control-parents').replaceChildren();
    $('control-paused').checked=false;
    text('control-error','');
    for (const c of [resources, expandedOff, inventories, health]) c.clear();
    for (const dlg of document.querySelectorAll('dialog[open]')) dlg.close();
    for (const id of ['manager-token','label-name','label-location','search','plugin-file','password','ssid','bridge-config',
        'rule-json','plugin-settings','node-id','node-ip','recovery-file']) $(id).value = '';
    for (const id of ['tree','info','inventory','script-list','details','device-title','node-title','trail','summary',
        'routes','networks','plugin-id','recovery-log','sensor-list','port','edit-target']) $(id).replaceChildren();
    clearIdentity();
    $('devices').hidden = true;
    $('login').hidden = false;
    text('host-label','Gateway');
    text('host-limitations','');
    controls();
}

async function request(path, body, signal) {
    if (!token) throw Error('请先连接网关');
    const credential = token;
    const r = await fetch(path, {
        method:'POST', redirect:'error', cache:'no-store', body, signal,
        headers:{Authorization:'Bearer '+credential, 'Content-Type':path==='/package'?'application/zip':'application/json'}
    });
    if (credential !== token) throw Error('管理连接已变更');
    if (r.status===401 || r.status===403) {
        disconnect();
        throw Error('管理令牌无效、权限不足或访问来源不匹配，请重新连接');
    }
    const j = await r.json();
    if (!r.ok || j.error) throw Error(typeof j.error==='string'? j.error : '请求失败');
    return j;
}
const rpc = (operation, extra={}, signal) => request('/rpc', JSON.stringify({operation,...extra}), signal);
async function deviceRequest(d, command, args={}) {
    const r = await rpc('node.request',{deviceId:d.deviceId,port:d.usbPort||'AUTO',command,arguments:args});
    if (!r.result?.ok || r.result.deviceId!==d.deviceId) throw Error(r.result?.error?.code||'设备未响应或身份不匹配');
    return r.result;
}
const node = (command, args) => deviceRequest(selected,command,args);
async function manage(command,args={}) {
    if (!usbAvailable(selected)) throw Error('此操作需要 USB 连接');
    const r = await rpc('usb.manage',{deviceId:selected.deviceId,port:selected.usbPort,command,arguments:args});
    return r.result;
}
function button(id,fn,success='操作完成') {
    $(id).onclick = async()=>{
        if (working) return;
        working=true;
        $(id).disabled=true;
        controls();
        text('status','正在操作…');
        try { await fn(); text('status',success); }
        catch(e) {
            text('status','操作失败：'+e.message);
            for (const [dlg,output] of [['detail','details'],['recovery','recovery-log'],['label-editor','label-error'],['control-editor','control-error']])
                if ($(dlg).open) text(output,e.message);
        } finally {
            working=false;
            $(id).disabled=id==='flash'&&!verifiedIdentity;
            controls();
        }
    };
}

// A resource's presentation path is deliberately separate from the ID used in an RPC.
function resource(kind,id,title,record,state) {
    return {kind,id,title,record,state,key:JSON.stringify([kind,id]),children:[]};
}
function status(d) {
    return reachable && (d.status==='online' || d.status==='offline') ? d.status : 'unknown';
}
function routes(d) {
    return [d.usbPort && 'USB · '+d.usbPort, d.ip && 'Wi-Fi / LAN · '+d.ip,
        d.transport==='adapter' && '适配器 · '+d.adapterKind].filter(Boolean).join(' / ') || '暂无连接信息';
}
function deviceResources(d, parent) {
    const state = parent==='online' ? status(d) : 'unknown';
    const item = resource('device',d.deviceId,d.name||d.deviceId,d,state);
    const inventory = inventories.get(d.deviceId);
    for (const s of inventory?.sensors || []) {
        const sensor = resource('sensor',[d.deviceId,s.id],s.model||s.id,s,state);
        for (const signal of s.signals || []) {
            sensor.children.push(resource('signal',[d.deviceId,s.id,signal.id],
                [signal.id,signal.unit].filter(Boolean).join(' · '),signal,state));
        }
        item.children.push(sensor);
    }
    return item;
}

function buildTree() {
    const g = snapshot.gateway;
    const root = resource('gateway',g.gatewayId,g.name||$('host-label').textContent,g,status(g));
    const mounts = new Map(), owners = new Map();
    for (const m of snapshot.mounts || []) {
        const branch = resource('mount',m.gatewayId,m.name||m.gatewayId,m,status(m));
        mounts.set(m.gatewayId,branch);
        owners.set(m.adapterId,branch);
    }
    // Orphaned, cyclic or disconnected upstream routes must not report a healthy child.
    for (const m of mounts.values()) {
        const seen=new Set([m.id]);
        let parentId=m.record.parentId;
        let parent=mounts.get(parentId)||root;
        while(parentId!==root.id) {
            const upstream=mounts.get(parentId);
            if (!upstream || seen.has(parentId) || seen.size>32) {
                parent=root; m.state='unknown'; break;
            }
            if (upstream.state!=='online') m.state='unknown';
            seen.add(parentId);
            parentId=upstream.record.parentId;
        }
        if (root.state!=='online') m.state='unknown';
        parent.children.push(m);
    }
    for (const d of snapshot.devices) {
        const remote=d.adapterKind==='gateway';
        const parent=remote?owners.get(d.adapterId):root;
        const item=deviceResources(d,parent?.state);
        if (remote) item.source=parent?.title || '未连接的挂载';
        (parent||root).children.push(item);
    }
    const service=resource('service','scripts','网关脚本',{},root.state);
    for (const s of scripts || [])
        service.children.push(resource('script',s.id,s.id,s,root.state));
    root.children.push(service);
    if (view==='link') return [root];

    // Reuse the effective state computed in the access tree, even under an unrelated location.
    const groups = new Map();
    function group(item) {
        const location = item.record.location || '';
        const path = location.split('/').map(x=>x.trim()).filter(Boolean);
        let items = groups;
        for (const key of path.length?path:['未分组']) {
            if (!items.has(key)) items.set(key,new Map());
            items=items.get(key);
        }
        if (!items.has(null)) items.set(null,[]);
        const children=item.children.filter(x=>x.kind==='device'||x.kind==='mount');
        item.children=item.children.filter(x=>!children.includes(x));
        items.get(null).push(item);
        children.forEach(group);
    }
    group(root);
    function locations(items,path=[]) {
        const nodes=[...(items.get(null)||[])];
        for (const [name,sub] of items) if(name!==null) {
            const branch=resource('location',path.concat(name),name,{},null);
            branch.children=locations(sub,branch.id);
            nodes.push(branch);
        }
        return nodes;
    }
    return locations(groups);
}

function selectItem(item) {
    if (working) return;
    focusKey=item.key;
    render();
    if (window.matchMedia('(max-width:800px)').matches) $('node-title').scrollIntoView({block:'nearest'});
}
function treeBranch(item,parents,query,showAll) {
    item.trail=parents;
    resources.set(item.key,item);
    const hit=showAll || !query || [item.title,item.id,item.record.location,item.record.adapterKind].join(' ').toLowerCase().includes(query);
    const children=el('ul','');
    for (const child of item.children) {
        const row = treeBranch(child,parents.concat(item.title),query,hit);
        if (row) children.append(row);
    }
    if (!hit && !children.childElementCount) return null;
    const row=el('li',''), active=focusKey===item.key;
    const branch=el('div','','branch'+(active?' active':''));
    if (item.children.length) {
        const exp=el('button','','toggle');
        const update=()=>{
            exp.textContent=children.hidden?'▸':'▾';
            exp.setAttribute('aria-expanded',String(!children.hidden));
            exp.setAttribute('aria-label',(children.hidden?'展开':'收起')+item.title);
        };
        children.hidden=!query && expandedOff.has(item.key);
        exp.onclick=()=>{
            children.hidden=!children.hidden;
            if(children.hidden)expandedOff.add(item.key);else expandedOff.delete(item.key);
            update();
        };
        update(); branch.append(exp);
    } else branch.append(el('span','','spacer'));
    const heading=el('h3',''), pick=el('button','','node');
    pick.dataset.key=item.key;
    pick.setAttribute('aria-current',String(active));
    if (item.state) pick.append(el('span','◉ ','dot '+item.state));
    pick.append(document.createTextNode(item.title));
    const caption={location:'位置',service:'服务',script:'脚本',sensor:'传感器',signal:'信号',gateway:'网关',mount:'挂载网关',
        device:item.source?'已共享':item.record.adapterKind||'设备'}[item.kind];
    const sub=el('small',[caption,item.state && statusText[item.state]].filter(Boolean).join(' · '));
    sub.setAttribute('aria-hidden','true');
    pick.title=sub.textContent;
    pick.append(sub);
    pick.onclick=()=>selectItem(item);
    heading.append(pick);
    branch.append(heading);
    if (item.kind==='device'&&!item.source) {
        const action=el('button','管理设备','manage-device');
        action.onclick=()=>openDevice(item);
        branch.append(action);
    }
    row.append(branch,children);
    return row;
}
function renderTree() {
    resources.clear();
    const tree=el('ul',''), q=$('search').value.trim().toLowerCase();
    const focused=$('tree').contains(document.activeElement)?document.activeElement.dataset.key:null;
    for (const root of buildTree()) {
        const row=treeBranch(root,[],q,false);
        if(row)tree.append(row);
    }
    $('tree').replaceChildren(tree);
    if (focused) for(const b of $('tree').querySelectorAll('.node'))
        if(b.dataset.key===focused)b.focus({preventScroll:true});
    $('by-link').setAttribute('aria-pressed',String(view==='link'));
    $('by-place').setAttribute('aria-pressed',String(view==='place'));
    $('no-results').hidden=tree.childElementCount>0 && snapshot.devices.length>0;
    text('no-results',$('no-results').hidden ? '' :
      q && !tree.childElementCount ? '没有匹配的资源' : '尚未发现设备。已配网设备需与网关处于同一局域网。');
}


const mib = bytes => Number.isFinite(bytes)? (bytes/1048576).toFixed(1)+' MiB':'—';
const kib = bytes => Number.isFinite(bytes)? (bytes/1024).toFixed(1)+' KiB':'—';
const when = utc => utc && Number.isFinite(Date.parse(utc))? new Date(utc).toLocaleString():'—';
const duration = s => Number.isFinite(s)?Math.floor(s/3600)+' 时 '+Math.floor(s%3600/60)+' 分 '+Math.floor(s%60)+' 秒':'—';
function facts(list, target=$('info')) {
    const dl=el('dl','');
    for (const [key,value] of list) {
        const line=el('div','','kv');
        line.append(el('dt',key),el('dd',value??'—'));
        dl.append(line);
    }
    target.append(dl);
}
function tiles(list) {
    const grid=el('div','','tiles');
    for (const [label,value] of list) {
        const tile=el('div','','tile');
        tile.append(el('small',label),el('strong',value));
        grid.append(tile);
    }
    $('info').append(grid);
}

function gatewayPanel(g) {
    text('summary',reachable?'查看此网关的资源、订阅和已登记设备。标签变更不会修改设备身份。':
        '无法更新网关状态。下级设备状态未知，请先检查网关进程和连接。');
    if (snapshot.labelsAvailable===false) $('info').append(el('p','本机标签文件损坏或无法访问，已停用编辑。','warn'));
    if (reachable && host.capabilities.gatewayTree) {
        tiles([
            ['进程 CPU', Number.isFinite(g.cpuPercent)?g.cpuPercent+'%':'等待采样'],
            ['内存工作集',mib(g.workingSetBytes)],
            ['在线 / 全部设备',g.onlineDevices+' / '+g.totalDevices]
        ]);
        facts([['运行时长',duration(g.uptimeSeconds)],['进程私有内存',mib(g.privateBytes)],
            ['活跃订阅',g.subscriptionSignals+' 路信号 · '+g.subscriptionDevices+' 个设备'],
            ['挂载网关',(snapshot.mounts||[]).length+' 个'],['网关版本',g.version]]);
        $('info').append(el('small','CPU 按逻辑处理器数量折算，首次采样后显示。指标仅统计网关主进程。'));
    }
    facts([['网关 ID',g.gatewayId||'当前版本未提供'],['运行平台',$('host-label').textContent],['位置',g.location||'未分组']]);
    const control=snapshot.mountControl;
    if (pendingControl!==null)
        $('info').append(el('p','父网关设置待确认，可刷新设备查看生效状态。','warn'));
    if (reachable && control?.parents?.length) {
        const current=control.parents.find(p=>p.role==='primary');
        facts([['当前主控',control.paused?'已暂停父网关操作':current?.gatewayId||'暂无主控']]);
    }
}

// The editor only reorders already granted peers. Roles remain attached to
// their actual IDs until the exporter acknowledges the new policy.
function renderParents() {
    const list=$('control-parents');
    list.replaceChildren();
    parentOrder.forEach((p,index)=>{
        const row=el('li','','parent-row'), title=el('div','');
        const role={primary:'当前主控',standby:'候选',offline:'离线'}[p.role];
        const actions=p.actions.map(a=>({'wol.send':'唤醒电脑','sampling.set':'调整采样'}[a]||a));
        title.append(el('code',p.gatewayId),el('small',[role,...actions].join(' · '),p.role==='primary'?'online':'muted'));
        row.append(el('strong',index+1),title);
        for (const [direction,label] of [[-1,'上移'],[1,'下移']]) {
            const dest=index+direction, move=el('button',direction<0?'↑':'↓');
            move.setAttribute('aria-label',label+'第 '+(index+1)+' 位父网关');
            move.title=label;
            move.disabled=!parentOrder[dest];
            move.onclick=()=>{
                if (working) return;
                [parentOrder[index],parentOrder[dest]]=[parentOrder[dest],parentOrder[index]];
                renderParents();
                const buttons=list.children[dest].querySelectorAll('button');
                const next=buttons[direction<0?0:1];
                (next.disabled?list.children[dest].querySelector('button:enabled'):next).focus();
            };
            row.append(move);
        }
        list.append(row);
    });
}
button('edit-control',async()=>{
    const control=snapshot.mountControl;
    parentOrder=[...control.parents];
    $('control-paused').checked=control.paused;
    text('control-error','');
    renderParents();
    $('control-editor').showModal();
});
button('save-control',async()=>{
    const {revision}=snapshot.mountControl;
    const args={revision,paused:$('control-paused').checked,order:parentOrder.map(p=>p.gatewayId)};
    $('control-paused').disabled=true;
    try {
        const result=await rpc('gateway.controlOrder',{arguments:args});
        if (!result.saved || result.revision!==revision+1) throw Error('设置未确认，请取消并刷新后重试');
        pendingControl=result.revision;
        $('control-editor').close();
        renderPanel();
    } finally { $('control-paused').disabled=false; }
},'设置已提交，等待网关确认');

function healthPanel(d) {
    const h=health.get(d.deviceId);
    if (!h || !reachable) return;
    const container=$('inventory');
    const {value:v,at}=h;
    container.append(el('h3','节点健康'),el('small','手动读取于 '+when(at)+'，以下为当时快照'));
    facts([
        ['板端运行时长',duration(v.health?.uptimeMs/1000)],
        ['可用堆内存',kib(v.health?.heapFreeBytes)],['文件系统可用',kib(v.health?.freeBytes)],
        ['后台采样',v.sampling?.enabled?v.sampling.intervalMs+' ms':'停用'],
        ['已启用插件',v.services?.pluginsEnabled],['已启用规则',v.services?.rulesEnabled],
        ['安全模式',v.services?.safeMode==null?'—':v.services.safeMode?'是':'否'],
        ['无线桥',v.bridge?.running?v.bridge.role:'未运行']
    ],container);
    const children=Array.isArray(v.bridge?.children)?v.bridge.children:[];
    if (children.length) facts(children.map(c=>[c.id,c.status]),container);
}

function devicePanel(item) {
    const d=item.record, inv=inventories.get(d.deviceId);
    text('summary',item.state==='unknown'?'上级连接不可用，暂时无法确认此设备状态。':
        item.source?'此处展示共享的只读信号。维护和授权由来源网关负责。':
        d.transport==='adapter'?'外部虚拟设备，仅提供已授权信号。':
        '可按需读取传感器与节点能力。点击目录中的“管理设备”查看本机可用的操作。');
    const meta=[['设备 ID',d.deviceId],['位置',d.location||'未分组'],['接入方式',routes(d)]];
    if (item.source) meta.push(['来源网关',item.source]);
    if (d.adapterId) meta.push(['适配器 ID',d.adapterId]);
    if (item.state==='online' && Number.isFinite(d.lux)) meta.push(['光照强度',d.lux+' lx']);
    meta.push(['最近采样',when(d.lastSampleUtc)]);
    facts(meta);
    if (inv) {
        $('inventory').append(el('h3','传感器'));
        if (!inv.sensors.length) $('inventory').append(el('p','此设备未报告传感器。'));
        for (const s of inv.sensors) $('inventory').append(el('p',s.model+' · '+s.id+'　'+
            (s.signals||[]).map(x=>[x.id,x.unit].filter(Boolean).join(' ')).join(' / ')));
        if (inv.error) $('inventory').append(el('p','设备能力暂不可读。','warn'));
    }
    healthPanel(d);
}

function renderPanel() {
    const item=resources.get(focusKey);
    const r=item.record;
    const device=item.kind==='device';
    const gateway=item.kind==='gateway';
    const showLabel=host.capabilities.gatewayTree && snapshot.labelsAvailable!==false && (gateway || device);
    text('trail',item.trail.join(' / ')||'资源目录');
    text('node-title',item.title);
    text('node-state',statusText[item.state]||'位置分组');
    $('node-state').className='pill '+(item.state||'');
    $('edit-label').hidden=!showLabel;
    $('edit-control').hidden=!gateway || !reachable || !snapshot.mountControl?.parents?.length;
    $('load-sensors').hidden=!device || (!!item.source && item.state!=='online');
    $('read-health').hidden=!device || !!item.source || !inventories.get(r.deviceId)?.hasHealth;
    $('load-scripts').hidden=!host.capabilities.scriptsList || (!gateway && item.kind!=='service');
    $('info').replaceChildren();
    $('inventory').replaceChildren();
    text('summary','');
    switch(item.kind) {
        case 'gateway': gatewayPanel(r); break;
        case 'device': devicePanel(item); break;
        case 'location':
            text('summary','位置视图仅改变显示分组。连接关系、权限和订阅保持不变。');
            facts([['位置',item.id.join(' / ')],['直接下级',item.children.length]]); break;
        case 'mount':
            text('summary',item.state==='online'?'此处展示来源网关共享的信号。父网关操作需要来源网关单独授权。':
                '优先检查上级网关及挂载连接。其下节点标记为状态未知，其他分支可继续工作。');
            facts([['网关 ID',r.gatewayId],['上级 ID',r.parentId],['位置',r.location||'未分组'],['适配器',r.adapterId]]); break;
        case 'service':
            text('summary','由网关主机执行。可通过顶部“网关插件 / 脚本”查看安装与验证命令。');
            if (scripts) facts([['已读取脚本',scripts.length],['已启用',scripts.filter(s=>s.enabled).length]]);
            break;
        case 'script':
            facts([['脚本 ID',r.id],['执行位置',$('host-label').textContent],['配置',r.status==='invalid'?'无效':r.enabled?'已启用':'已停用']]); break;
        case 'sensor':
            facts([['所属设备',item.id[0]],['传感器 ID',r.id],['型号',r.model],['驱动',item.state==='online'?r.driver?.status:'—']]); break;
        case 'signal':
            facts([['所属设备',item.id[0]],['传感器 ID',item.id[1]],['信号 ID',r.id],['类型',r.valueType],['单位',r.unit]]); break;
    }
}
function render() {
    if (!snapshot || !host) return;
    const rootKey=JSON.stringify(['gateway',snapshot.gateway.gatewayId]);
    if (!focusKey) focusKey=rootKey;
    renderTree();
    if (!resources.has(focusKey)) {focusKey=rootKey;renderTree();}
    renderPanel();
    $('devices').hidden=false;
    controls();
}

async function list(scan=false, background=false) {
    const count=++refreshNumber;
    const abort=new AbortController();
    const timeout=setTimeout(()=>abort.abort(),scan?45000:10000);
    try {
        if (scan && host.capabilities.usbDiscovery) await rpc('usb.discover',{},abort.signal);
        if (scan) await rpc('discover',{},abort.signal);
        const next=await rpc(host.capabilities.gatewayTree?'gateway.snapshot':'list',{},abort.signal);
        if (!host || count!==refreshNumber || (background && (working || document.querySelector('dialog[open]')))) return;
        if (!host.capabilities.gatewayTree) next.gateway={gatewayId:'',status:'online'};
        if (!next.gateway || !Array.isArray(next.devices)) throw Error('网关目录响应无效');
        if (snapshot?.gateway.gatewayId!==next.gateway.gatewayId) {
            inventories.clear(); health.clear(); expandedOff.clear(); scripts=null; focusKey='';
            pendingControl=null;
        }
        if (pendingControl!==null && next.mountControl?.revision>=pendingControl) {
            pendingControl=null;
            if (background) text('status','已更新父网关设置');
        }
        const known=new Set(next.devices.map(d=>d.deviceId));
        for (const id of inventories.keys()) if (!known.has(id)) inventories.delete(id);
        for (const d of next.devices) if (d.status!=='online') health.delete(d.deviceId);
        for (const id of health.keys()) if (!known.has(id)) health.delete(id);
        snapshot=next;
        reachable=true;
        text('last-update','网关快照 · '+new Date().toLocaleTimeString());
        render();
    } catch (e) {
        if (count===refreshNumber && host && (!background || !working)) {
            reachable=false;
            scripts=null; health.clear();
            text('last-update','网关连接中断，显示上次目录。请刷新重试。');
            render();
        }
        throw e;
    } finally { clearTimeout(timeout); }
}
for (const [id,next] of [['by-link','link'],['by-place','place']])
    $(id).onclick=()=>{view=next;expandedOff.clear();render();};
$('search').oninput=()=>{if(snapshot){renderTree();controls();}};
button('edit-label',async()=>{
    const item=resources.get(focusKey);
    editing={kind:item.kind,id:item.id};
    text('edit-target',item.id);text('label-error','');
    $('label-name').value=item.record.name||'';
    $('label-location').value=item.record.location||'';
    $('label-editor').showModal();
});
button('save-label',async()=>{
    const res=await rpc('gateway.label',{arguments:{...editing,name:$('label-name').value.trim(),location:$('label-location').value.trim()}});
    if (!res.saved) throw Error('标签未保存');
    $('label-editor').close();
    $('search').value='';
    expandedOff.clear();
    await list();
});
button('load-sensors',async()=>{
    const d=resources.get(focusKey).record;
    const result=await deviceRequest(d,'sensors.list');
    const info={sensors:result.sensors,hasHealth:false};
    try {
        const model=await deviceRequest(d,'node.info');
        info.hasHealth=Array.isArray(model.software?.operations)&&model.software.operations.includes('gateway.snapshot');
    } catch(e) { if(!host) throw e; info.error=true; }
    inventories.set(d.deviceId,info);
    expandedOff.delete(focusKey);
    render();
});
button('read-health',async()=>{
    const d=resources.get(focusKey).record;
    health.delete(d.deviceId);
    renderPanel();
    const result=await deviceRequest(d,'gateway.snapshot');
    const value=result.extensions?.['fcs.gateway'];
    if(!value?.health)throw Error('未找到节点健康数据');
    health.set(d.deviceId,{value,at:new Date().toISOString()});
    renderPanel();
});
button('load-scripts',async()=>{
    scripts=(await rpc('scripts.list')).scripts;
    expandedOff.delete(JSON.stringify(['service','scripts']));
    render();
});

async function openDevice(item) {
    if (working || !reachable || item.source) return;
    const d=item.record;
    focusKey=item.key;
    selected=d;
    pluginItems=[];
    $('plugin-id').replaceChildren();
    $('plugin-settings').value='{}';
    $('rule-json').value='{"rules":[]}';
    for (const id of ['password','ssid','plugin-file','bridge-config']) $(id).value='';
    $('networks').replaceChildren();
    text('device-title',d.deviceId);
    text('routes',routes(d));
    for (const id of ['usb-controls','wifi-scan','plugins','rules']) $(id).disabled=!usbAvailable(d);
    $('remove-node').hidden=!host.capabilities.nodeConfiguration || d.transport==='adapter';
    text('device-limitations',d.transport==='adapter'?'外部虚拟设备，只读。信号映射与授权在 Gateway 适配器配置中管理。':
        usbAvailable(d)?'USB 管理可用，操作仍以设备报告能力为准。':'局域网只读连接。配网、采样设置、设备插件和恢复出厂需要连接支持 USB 的网关。');
    text('details','正在读取…');
    $('sensor-list').replaceChildren();
    $('detail').showModal();
    working=true;
    controls();
    try { await showSensors(); }
    catch(e) { text(host?'details':'status',e.message); }
    finally {working=false;controls();}
}

async function showSensors(){const data=await node('sensors.list');inventories.set(selected.deviceId,{...inventories.get(selected.deviceId),sensors:data.sensors});$('sensor-list').replaceChildren();for(const s of data.sensors){const line=el('div',s.model+' · '+s.id+' · '+s.driver.status);for(const enabled of [true,false]){const toggle=el('button',enabled?'启用 1 秒后台采样':'停用后台采样');toggle.disabled=!usbAvailable(selected);toggle.onclick=async()=>{if(working||!confirm('确认'+toggle.textContent+'？'))return;working=true;toggle.disabled=true;try{text('details',await node('sampling.set',{sensorId:s.id,enabled,intervalMs:1000}));}catch(e){text('details',e.message)}finally{working=false;toggle.disabled=!usbAvailable(selected)}};line.append(toggle);}$('sensor-list').append(line);}text('details',data)}
async function plugins(){const r=await node('plugin.list');pluginItems=r.plugins||[];$('plugin-id').replaceChildren();for(const p of pluginItems){const o=el('option',p.id+' · '+(p.enabled?'启用':'停用'));o.value=p.id;$('plugin-id').append(o)}$('plugin-id').onchange=()=>{$('plugin-settings').value=JSON.stringify(pluginItems.find(p=>p.id===$('plugin-id').value)?.settings||{},null,2)};$('plugin-id').onchange();text('details',r)}
button('refresh',()=>list());button('scan',()=>list(true));button('sensors',showSensors);button('plugins',plugins);button('rules',async()=>{const r=await node('rules.list');$('rule-json').value=JSON.stringify({rules:r.rules||[]},null,2);text('details',r)});
button('wifi-scan',async()=>{const r=await manage('wifi.scan');$('networks').replaceChildren();for(const n of r.networks||[]){const o=el('option','');o.value=n.ssid;$('networks').append(o)}text('details',r)});
button('wifi-save',async()=>{try{text('details',await manage('wifi.configure',{ssid:$('ssid').value,password:$('password').value}));}finally{$('password').value=''}});
button('reboot',async()=>{if(confirm('重启所选设备？'))text('details',await manage('reboot'))});
button('factory',async()=>{if(confirm('恢复出厂设置？将清除设备配置，请之后重新读取状态。'))text('details',await manage('factory.reset'))});
button('install',async()=>{const f=$('plugin-file').files[0];if(!f||f.size>12288)throw Error('请选择不超过 12 KiB 的插件 JSON');if(!confirm('确认安装此可信插件？'))return;const bytes=new Uint8Array(await f.arrayBuffer()), p=JSON.parse(new TextDecoder().decode(bytes));const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');const r=await node('plugin.begin',{id:p.id,size:bytes.length,sha256:sha});try{for(let offset=0;offset<bytes.length;offset+=512){const hex=Array.from(bytes.slice(offset,offset+512),b=>b.toString(16).padStart(2,'0')).join('');await node('plugin.chunk',{token:r.token,offset,hex})}await node('plugin.commit',{token:r.token})}catch(e){try{await node('plugin.abort',{token:r.token})}catch{}throw e}await plugins()});
button('enable',async()=>{if(!confirm('保存参数并允许插件执行动作？'))return;await node('plugin.configure',{id:$('plugin-id').value,enabled:true,settings:JSON.parse($('plugin-settings').value)});await plugins()});
button('disable',async()=>{const p=pluginItems.find(p=>p.id===$('plugin-id').value);if(!p)throw Error('先读取插件');await node('plugin.configure',{id:p.id,enabled:false,settings:p.settings});await plugins()});
for(const [id,command] of [['run','plugin.run'],['rollback','plugin.rollback'],['remove','plugin.remove']])button(id,async()=>{if(confirm('确认对所选插件执行：'+$(id).textContent+'？')){text('details',await node(command,{id:$('plugin-id').value,...(id==='run'?{arguments:{}}:{})}));if(id!=='run')await plugins()}});
button('safe',async()=>text('details',await node('plugin.recover')));button('rule-save',async()=>{if(confirm('保存设备规则？规则可触发已启用插件的动作。'))text('details',await node('rules.set',JSON.parse($('rule-json').value)))});
button('scripts',async()=>{const result=await rpc('scripts.list');scripts=result.scripts;render();text('script-list',result);$('gateway').showModal()});
let verifiedIdentity=null;
function clearIdentity(){verifiedIdentity=null;$('flash').disabled=true;text('identity-result','尚未验证；普通 C3 不可重装。')}
$('port').onchange=clearIdentity;
button('verify-device',async()=>{clearIdentity();const port=$('port').value;if(!port)throw Error('请选择 USB 端口');const r=await rpc('recovery.inspect',{port});verifiedIdentity={port,...r.identity};text('identity-result',r.identity);$('flash').disabled=false;});
async function ports(){clearIdentity();const r=await rpc('recovery.ports');$('port').replaceChildren();for(const p of r.ports){const o=el('option',p);o.value=p;$('port').append(o)}}
button('recover',async()=>{$('recovery').showModal();await ports()});button('ports',ports);
button('flash',async()=>{if(!verifiedIdentity||verifiedIdentity.port!==$('port').value)throw Error('请先验证 FCS 身份');const f=$('recovery-file').files[0];if(!$('erase').checked||!$('port').value||!f||f.size>6*1024*1024)throw Error('请选择端口、恢复包并确认清空');if(!confirm('将清空 '+$('port').value+' 并重装。请保持 USB 连接。'))return;const upload=await request('/package',await f.arrayBuffer());const start=await rpc('recovery.start',{port:$('port').value,arguments:{path:upload.path,confirmErase:true,identity:verifiedIdentity.identity}});text('recovery-log','正在重装，请勿拔线…');while(true){await new Promise(resolve=>setTimeout(resolve,1000));const s=await rpc('recovery.status');text('recovery-log',s.recovery);if(s.recovery.state==='failed')throw Error(s.recovery.message);if(s.recovery.state==='succeeded'){clearIdentity();break;}}});
for(const [id,dlg] of [['close-detail','detail'],['close-gateway','gateway'],['close-recovery','recovery'],['close-node','node-config'],['cancel-label','label-editor'],['cancel-control','control-editor']])$(id).onclick=()=>{if(!working)$(dlg).close()};
for(const id of ['detail','gateway','recovery','node-config','label-editor','control-editor'])$(id).addEventListener('cancel',e=>{if(working)e.preventDefault()});
async function connect(){
    host=null;controls();
    const description=await rpc('manager.capabilities');
    if(description.managerVersion!==1||!description.capabilities)throw Error('网关版本不支持此管理页面');
    host=description;$('login').hidden=true;controls();
    text('host-label',description.platform==='windows'?'Windows Gateway':'Linux / Docker Gateway');
    text('host-limitations',description.limitations);
    text('scan',host.capabilities.usbDiscovery?'扫描 USB / 局域网':'扫描局域网');
    for(const node of document.querySelectorAll('.script-command'))node.textContent=description.scriptCommand;
    await list();
}
button('connect',async()=>{token=$('manager-token').value.trim();$('manager-token').value='';await connect()});
button('disconnect',disconnect);
button('add-node',async()=>{$('node-id').value='';$('node-ip').value='';$('node-config').showModal()});
button('save-node',async()=>{await rpc('nodes.save',{deviceId:$('node-id').value.trim(),ip:$('node-ip').value.trim()});$('node-config').close();await list()});
button('remove-node',async()=>{if(!confirm('移除此网关中的设备登记？设备自身配置与历史不会清除，再次扫描可能重新发现。'))return;await rpc('nodes.remove',{deviceId:selected.deviceId});$('detail').close();selected=null;await list()});
controls();
if(token)connect().catch(e=>{text('status',e.message);$('login').hidden=!!host});else $('login').hidden=false;

button('bridge-status',async()=>text('details',await node('bridge.status')));
button('bridge-save',async()=>{if(!usbAvailable(selected))throw Error('此操作需要 USB 连接');const configuration=JSON.parse($('bridge-config').value);if(!confirm('保存所选 C3 的无线桥接配置？BTHome 接收会暂停旧 BLE 查询服务。'))return;try{text('details',await node('bridge.configure',{configuration}));}finally{$('bridge-config').value=''}});
$('detail').addEventListener('close',()=>{
    for(const id of ['bridge-config','password','ssid','plugin-settings','rule-json','plugin-file'])$(id).value='';
    text('details','');
    selected=null;
    pluginItems=[];
    if(host)render();
});
setInterval(async()=>{
    if (!host?.capabilities.gatewayTree || document.hidden || working || polling || document.querySelector('dialog[open]')) return;
    polling=true;
    try { await list(false,true); }
    catch(e) { if(!host)text('status',e.message); }
    finally { polling=false; }
},15000);

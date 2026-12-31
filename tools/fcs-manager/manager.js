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
const pairing = new Map();
const statusText = {online:'在线', offline:'待读数 / 离线', unknown:'状态未知'};
const protectedC3 = d => /^c3-bh1750-[a-f0-9]{12}$/.test(d?.deviceId);
const isNetwork = d => d?.transport==='adapter' && d.adapterKind==='network' && d.deviceId.startsWith('ext-net-');
const usbAvailable = d => Boolean(host?.capabilities.usbManagement && d?.usbPort && d.transport !== 'adapter' && d.adapterKind !== 'gateway' &&
    (!host.capabilities.usbPairing || !protectedC3(d) || pairing.get(d.deviceId)?.result?.state==='owner'));
function controls() {
    for (const id of ['scan','refresh','scripts','add-node','disconnect','edit-label','load-sensors','open-network','read-health','load-scripts'])
        $(id).disabled = !host || working || (!reachable && !['refresh','disconnect'].includes(id));
    $('recover').disabled = !host?.capabilities.recovery || !reachable || working;
    $('remove-node').disabled = !host?.capabilities.nodeConfiguration || !reachable || working || !selected || selected.transport==='adapter';
    $('add-node').hidden = !host?.capabilities.nodeConfiguration;
    $('disconnect').hidden = !host;
    $('edit-control').disabled = !reachable || working || pendingControl!==null;
    for (const b of document.querySelectorAll('.manage-device,#quick-pairing button')) b.disabled = !reachable || working;
    for (const b of document.querySelectorAll('.node')) b.disabled = working;
}

function disconnect() {
    refreshNumber++;
    token = ''; host = null; snapshot = null; reachable = false; selected = null;
    pluginItems = []; scripts = null; editing = null; focusKey = ''; view = 'link';
    pendingControl=null;
    parentOrder=[];
    pairing.clear();
    hideSecret();
    $('owner-file').value='';
    $('quick-lan').replaceChildren();
    text('owner-result','');
    $('quick-devices').replaceChildren();
    $('quick-pairing').hidden=true;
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
async function deviceRequest(d, command, args={}, signal) {
    const r = await rpc('node.request',{deviceId:d.deviceId,port:d.usbPort||'AUTO',command,arguments:args},signal);
    if (!r.result?.ok || r.result.deviceId!==d.deviceId) throw Error(r.result?.error?.code||'设备未响应或身份不匹配');
    return r.result;
}
const node = (command, args) => deviceRequest(selected,command,args);
async function manage(command,args={}) {
    if (!usbAvailable(selected)) throw Error('此操作需要 USB 连接');
    const r = await rpc('usb.manage',{deviceId:selected.deviceId,port:selected.usbPort,command,arguments:args});
    // Ordinary USB status replies can contain credentials. Only the dedicated
    // owner dialogs above may render a network password.
    const {ok,sourceId,state,ip,apActive,bleEnabled,bleSupported,networks}=r.result;
    return {ok,sourceId,state,ip,apActive,bleEnabled,bleSupported,
        networks:Array.isArray(networks)?networks.map(n=>({ssid:n.ssid})):undefined};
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
    if (isNetwork(d)) return '网络节点';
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
                [isNetwork(d) && signal.label || signal.id,signal.unit].filter(Boolean).join(' · '),signal,state));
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
        device:item.source?'已共享':isNetwork(item.record)?'网络节点':item.record.adapterKind||'设备'}[item.kind];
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
        isNetwork(d)?'打开「信号与操作」查看节点上报的数据。可执行的操作取决于节点声明和网关授权。':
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
    $('open-network').hidden=!device || !!item.source || !isNetwork(r);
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

const pairingNotes = {
    pending:'正在核对设备与本机授权…',
    empty:'新设备或已清空。可按上方提示无线认领，也可通过 USB 将机主凭据直接保存到本机。',
    stale:'设备为空板，本机仍有旧凭据。仅在确认本机有权处置旧机主文件时重新认领。若没有重新认领按钮，请单独核对 access 下对应板号的文件。',
    owner:'已验证本机机主，可在设备树中管理并在 FC 勾选订阅。手机配对只准备此设备的光照分享配置，会替换上次选择。',
    reader:'本机只有读者凭据，不能通过 USB 管理或转授手机，请联系机主。',
    foreign:'设备已有机主，本机没有匹配的授权。借用请联系机主。若已购入，先按交接指南在可信电脑上通过 USB 核对完整板号，明确清空，重启后再认领。',
    legacy:'旧配置需要清空。先确认有权处置，在可信电脑通过 USB 核对完整板号，按交接指南明确清空，再重新扫描。',
    unsupported:'未识别到支持认领的固件。请核对设备来源与固件版本，切勿按芯片型号直接刷写。',
    storage:'无法安全保存本机凭据，未发起认领。请检查 Gateway 数据目录权限。',
    uncertain:'无法确认认领和凭据保存结果。请先刷新核对状态，不会自动重试。若凭据遗失，请按交接指南处理。',
    unverified:'无法验证设备。请核对固件、USB 数据线和机主授权，然后重新扫描。不要直接刷写。',
    changed:'连接或归属已变化，请重新扫描并核对设备。',
    noLight:'没有可读的 ambient-01 光照信号。请先在设备管理中安装并试读 BH1750。',
    cleared:'板上用户数据已清空，等待重启后再认领。本机文件和历史仍由原用户另行处理。',
    notFound:'未在局域网发现设备。请核对同一网络，扫描后再导入。',
    mobile:'已保存本机只读光照配置。解压 FCW 的 FCS-Mobile-Quick-Windows 测试附件，双击 FCS-Mobile-Quick.exe，在同一局域网用手机扫码。切换设备前请先关闭旧接入服务。'
};

const localPairing=()=>host?.capabilities.usbPairing && host.platform==='windows' && location.hostname==='127.0.0.1';
let secretTimer;
function hideSecret(){
    clearTimeout(secretTimer);
    for(const id of ['reset-ssid','reset-password','hotspot-summary','hotspot-password'])text(id,'');
    if($('reset-secret').open)$('reset-secret').close();
    if($('hotspot-secret').open)$('hotspot-secret').close();
}
$('secret-close').onclick=hideSecret;
$('hotspot-close').onclick=hideSecret;
$('reset-secret').addEventListener('close',hideSecret);
$('hotspot-secret').addEventListener('close',hideSecret);
document.addEventListener('visibilitychange',()=>{if(document.hidden)hideSecret()});
window.addEventListener('pagehide',hideSecret);

const setupAlphabet='23456789ABCDEFGHJKLMNPQRSTUVWXYZ';
async function setupName(id,ownershipId,nameIndex=0) {
    if(!Number.isInteger(nameIndex) || nameIndex<0 || nameIndex>65535)throw Error();
    const digest=async value=>new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value)));
    const bytes=await digest(nameIndex?id+'\n'+nameIndex:id);
    const pair=n=>'BCDFGHJKMNPRSTWY'[n>>2]+'AEOU'[n&3];
    const first=bytes[0]&63,last=bytes[4]&63;
    const segment=d=>[1,2,3].map(k=>setupAlphabet[d[k]&31]).join('');
    let middle=segment(bytes);
    if(ownershipId){
        const d=await digest(id+'\n'+ownershipId);
        const current=segment(d);
        middle=current===middle?setupAlphabet[(d[1]+1)&31]+current.slice(1):current;
    }
    return 'FC-'+pair(first)+'-'+middle+'-'+pair(first===last?(last+1)&63:last);
}

async function clearBoard(entry) {
    const {deviceId,port,result}=entry;
    if(!localPairing() || working || !reachable || pairing.get(deviceId)!==entry || !result.resetPin)return;
    if(prompt('仅限有权交接此设备的用户。核对 '+port+' 的实物，手动输入完整板号 '+deviceId)!==deviceId)return;
    if(!confirm('永久清空 '+deviceId+' 的家庭 Wi-Fi、授权、用户模块、插件与板上数据？新版保留本板配对热点和密码，有出厂光照预设时会重建该预设。此操作不可撤销。'))return;
    working=true;controls();
    try {
        const {pairing:answer}=await rpc('usb.clear',{deviceId,port,arguments:{confirm:'ERASE '+deviceId,resetPin:result.resetPin}});
        if(answer?.state!=='cleared')throw Error();
        entry.result={state:'cleared'};
        entry.note='';
        inventories.delete(deviceId);health.delete(deviceId);
        text('status',pairingNotes.cleared);
        const legacy=(answer.nameIndex===undefined || answer.nameIndex===0) && answer.apSsid==='FCS-'+deviceId.slice(-6);
        if(answer.apSsid && (!legacy && answer.apSsid!==await setupName(deviceId,null,answer.nameIndex) ||
            typeof answer.setupPassword!=='string' || !/^(?:[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{10}|[a-f0-9]{32})$/.test(answer.setupPassword)))throw Error();
        if(!document.hidden && localPairing() && answer.apSsid){
            text('reset-ssid',answer.apSsid);text('reset-password',answer.setupPassword);
            $('reset-secret').showModal();
            secretTimer=setTimeout(hideSecret,60000);
        }
    } catch {
        hideSecret();
        entry.result={state:'unverified'};
        text('status','清空结果未确认，未重试，请重新扫描核对。');
    } finally {
        working=false;controls();
        if(pairing.get(deviceId)===entry)showPairing(entry);
    }
}

$('owner-import').onclick=async()=>{
    if(!localPairing() || working || !reachable)return;
    const file=$('owner-file').files[0];
    $('owner-file').value='';
    if(!file || file.size>1024 || !file.size)return text('owner-result','请选择设备导出的机主 JSON 文件。');
    const session=token;
    working=true;controls();
    try {
        const content=await file.text();
        const {deviceId}=JSON.parse(content);
        if(!protectedC3({deviceId}) || token!==session || !localPairing())throw Error();
        text('owner-result','正在通过局域网核对设备授权…');
        const {pairing:answer}=await rpc('access.import',{deviceId,arguments:{content}});
        if(answer?.state==='stale')return text('owner-result','本机已有不同凭据，未覆盖。请由原用户单独处理原文件。');
        if(answer?.state==='notFound')return text('owner-result',pairingNotes.notFound);
        if(answer?.state!=='imported')throw Error();
        text('owner-result','已核验 '+deviceId+' 的局域网授权，凭据已保存在本机。回到 FC 勾选光照信号即可。');
        await list().catch(()=>text('status','请刷新设备列表。'));
    } catch {
        if(token===session)text('owner-result','未能确认授权。请核对机主 JSON、固件版本和局域网连接，检查本机私有目录后再试。');
    } finally {working=false;controls();}
};

function showWireless(devices) {
    const group=$('quick-lan');group.replaceChildren();
    for(const d of devices.filter(v=>protectedC3(v) && !v.usbPort && v.controlAllowed && v.status==='online' && v.ip)) {
        const row=el('div','','row'),action=el('button','手机配对');
        row.append(el('div',d.deviceId+' · 局域网 · 仅分享此设备的光照，替换上次选择'),action);
        group.append(row);
        action.onclick=async()=>{
            if(working || !reachable || !localPairing())return;
            working=true;controls();
            try {
                const {pairing:answer}=await rpc('access.mobile',{deviceId:d.deviceId,
                    arguments:{ownershipId:d.ownershipId,readerId:d.readerId}});
                text('owner-result',pairingNotes[answer?.state] || pairingNotes.unverified);
            } catch {text('owner-result','请确认设备与光照传感器在线。');}
            finally {working=false;controls();}
        };
    }
}

function gatewayHotspot(entry) {
    const {deviceId,port,result}=entry;
    const section=el('details',''),bar=el('div','','bar'),state=el('p','','muted');
    section.append(el('summary','网关热点'),el('small','默认关闭。开启后可同时接入 4 台设备，仅提供发现和签名读取。此热点独立于首次配对和限时配网热点。'),bar,state);
    for(const [action,label] of [['show','查看网关密码'],['enable','开启网关热点'],['disable','关闭网关热点']]){
        const button=el('button',label);
        button.disabled=working || !reachable;
        bar.append(button);
        button.onclick=async()=>{
            if(working || !reachable || !localPairing() || pairing.get(deviceId)!==entry || entry.result!==result)return;
            if(action!=='show' && !confirm('确认对 '+deviceId+' 执行「'+label+'」？'+
                (action==='enable'?'开启后将持续提供局域网读数接入，不能同时开启限时配网热点。':'连接此热点的设备将断开。')))return;
            working=true;controls();
            state.textContent='正在核验设备与机主授权…';
            try {
                const {ownershipId,readerId}=result;
                const {pairing:answer}=await rpc('usb.gateway',{deviceId,port,arguments:{ownershipId,readerId,action}});
                if(!localPairing() || pairing.get(deviceId)!==entry)return;
                if(answer?.state!=='gateway' || answer.gatewaySsid!==await setupName(deviceId,ownershipId,answer.nameIndex) ||
                    typeof answer.gatewayActive!=='boolean' || typeof answer.gatewayEnabled!=='boolean')throw Error();
                state.textContent=answer.gatewaySsid+' · '+(answer.gatewayActive?'运行中 · 192.168.8.1:8766':
                    answer.gatewayEnabled?'已启用，当前暂停。若家庭 Wi-Fi 也使用 192.168.8.x，请先更换家庭网络的网段。':'已关闭');
                if(action==='show' && !document.hidden){
                    if(typeof answer.gatewayPassword!=='string' || !/^[a-f0-9]{20}$/.test(answer.gatewayPassword))throw Error();
                    text('hotspot-summary',state.textContent);
                    text('hotspot-password',answer.gatewayPassword);
                    $('hotspot-secret').showModal();
                    secretTimer=setTimeout(hideSecret,60000);
                }
            } catch {
                hideSecret();
                state.textContent='无法核实网关热点状态。请检查设备固件和本机 USB 授权，刷新后再试。';
            } finally {working=false;controls();}
        };
    }
    return section;
}

function showPairing(entry) {
    const {deviceId,port,result,row}=entry;
    const info=el('div','');
    info.append(el('strong',deviceId+' · '+port),el('p',pairingNotes[result.state] || pairingNotes.unverified,
        result.state==='owner'?'online':'muted'));
    if(entry.note) info.append(el('p',entry.note,'online'));
    row.replaceChildren(info);
    if(/^[0-9a-f]{64}$/.test(result.resetPin)) {
        const transfer=el('details',''),clear=el('button','清空板上用户数据','warn');
        clear.disabled=working || !reachable;
        clear.onclick=()=>clearBoard(entry);
        transfer.append(el('summary','USB 交接'),clear);
        row.append(transfer);
    }
    const reclaim=result.state==='stale' && /^[0-9a-f]{64}$/.test(result.reclaimPin);
    const claim=result.state==='empty' || reclaim;
    if(!claim && result.state!=='owner')return;
    if(!claim)info.append(gatewayHotspot(entry));
    const action=el('button',reclaim?'USB 重新认领':claim?'USB 确认认领到本机':'手机配对',reclaim?'warn':claim?'primary':'');
    action.disabled=working || !reachable;
    row.append(action);
    action.onclick=()=>run(claim?'usb.claim':'usb.mobile');
    if(!claim && typeof result.discoveryEnabled==='boolean') {
        const enabled=result.discoveryEnabled;
        info.append(el('small','匿名蓝牙提示'+(enabled?'已开启':'已关闭')+'。开启后仅空闲开机时提示附近手机，最长 120 秒，不授予读取或控制权限。'));
        const toggle=el('button',enabled?'关闭开机提示':'开启开机提示');
        toggle.disabled=working || !reachable;
        toggle.onclick=()=>run('usb.discovery');
        row.append(toggle);
    }
    async function run(operation) {
        if(working || !reachable || !localPairing() || pairing.get(deviceId)!==entry || entry.result!==result)return;
        if(reclaim && prompt('将替换本机这块板的旧机主文件，旧订阅不会继承。请核对 '+port+' 的实物，手动输入完整板号 '+deviceId)!==deviceId)return;
        const discovery=operation==='usb.discovery';
        if(discovery && !confirm('确认'+(result.discoveryEnabled?'关闭':'开启')+' '+deviceId+' 的开机蓝牙提示？'))return;
        working=true;controls();
        entry.note='';
        text('status',claim?'正在认领并验证本机凭据…':discovery?'正在保存并回读提示设置…':'正在核对机主授权与光照模块…');
        const args=reclaim?{confirm:'RECLAIM '+deviceId,reclaimPin:result.reclaimPin}:
            claim?{confirm:'CLAIM '+deviceId}:{ownershipId:result.ownershipId,readerId:result.readerId};
        if(discovery)args.enabled=!result.discoveryEnabled;
        try {
            const answer=await rpc(operation,{deviceId,port,arguments:args});
            if(pairing.get(deviceId)!==entry)return;
            const state=answer.pairing?.state;
            if(!claim && (state==='mobile'||state==='noLight')) entry.note=pairingNotes[state];
            else entry.result=answer.pairing || {state:'unverified'};
            if(claim && state==='owner') {
                inventories.delete(deviceId);health.delete(deviceId);
                text('status','已认领并验证本机凭据。可在下方管理设备。');
            } else if(discovery && state==='owner')text('status','已从设备确认开机蓝牙提示设置。');
            else text('status',entry.note || pairingNotes[state] || pairingNotes.unverified);
        } catch {
            entry.result={state:claim?'uncertain':'unverified'};
            text('status',pairingNotes[entry.result.state]);
        } finally {
            working=false;
            if(pairing.get(deviceId)===entry)showPairing(entry);
            controls();
        }
    }
}

// Use only physical COM endpoints from the existing discovery loop. A fresh
// snapshot never claims, clears, launches a helper, or writes a phone config.
function syncPairing(devices,refresh) {
    if(!localPairing())return;
    $('quick-pairing').hidden=false;
    showWireless(devices);
    const list=$('quick-devices');
    const attached=devices.filter(d=>protectedC3(d) && /^COM[1-9][0-9]{0,4}$/.test(d.usbPort) &&
        d.transport!=='adapter' && !d.adapterKind);
    for(const [id,entry] of pairing) {
        if(refresh || !attached.some(d=>d.deviceId===id && d.usbPort===entry.port)) {
            entry.row.remove();pairing.delete(id);
        }
    }
    if(!pairing.size)list.replaceChildren();
    if(!attached.length)list.append(el('p','二手交接或备用认领时请接 USB 数据线，点「扫描 USB / 局域网」。已绑定设备无法无线清空。','muted'));
    for(const d of attached) {
        if(pairing.has(d.deviceId))continue;
        const deviceId=d.deviceId,port=d.usbPort;
        const entry={deviceId,port,result:{state:'pending'},row:el('div','','row')};
        pairing.set(deviceId,entry);list.append(entry.row);showPairing(entry);
        rpc('usb.probe',{deviceId,port}).then(reply=>reply.pairing).catch(()=>null).then(result=>{
            if(pairing.get(deviceId)!==entry)return;
            entry.result=result || {state:'unverified'};
            showPairing(entry);
        });
    }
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
        syncPairing(next.devices,!background);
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

// The network device supplies its own signal and action catalogue. Opening or
// refreshing the panel only reads data. Only the confirmed action can write.
const networkPanel=$('network-panel');
let networkDevice=null, networkCatalog=null;
function networkResult(message,warning=false) {
    $('network-result').className=warning?'warn':'';
    text('network-result',message);
}
function resetNetwork() {
    resetNetworkControls();
    networkResult('');
    $('network-readings').replaceChildren();
    text('network-note','');
}
networkPanel.onclose=()=>{
    networkDevice=null;
    resetNetwork();
    text('network-id','');
    if (host) render();
};
$('network-close').onclick=()=>{if(!working) networkPanel.close();};
networkPanel.oncancel=e=>{if(working)e.preventDefault();};
$('open-network').onclick=()=>openDevice(resources.get(focusKey));

async function networkTask(action) {
    const d=networkDevice;
    if (working || !host || !d || !networkPanel.open || !reachable) return;
    working=true;
    controls();
    for (const id of ['network-close','network-fields','network-refresh']) $(id).disabled=true;
    const abort=new AbortController(), timeout=setTimeout(()=>abort.abort(),12000);
    try { await action(d,abort.signal); }
    finally {
        clearTimeout(timeout);
        working=false;
        $('network-close').disabled=$('network-refresh').disabled=false;
        $('network-fields').disabled=!(networkCatalog?.online && networkCatalog.enabled);
        controls();
    }
}

function openNetwork(d) {
    networkDevice=d;
    text('network-id',[d.name,d.deviceId].filter(Boolean).join(' · '));
    networkPanel.showModal();
    return networkTask(loadNetwork);
}
$('network-refresh').onclick=()=>networkTask(loadNetwork);

async function networkCapabilities(d,signal) {
    const r=await rpc('network.controls',{deviceId:d.deviceId},signal);
    if (r.protocol!=='fcs-gateway/1' || r.deviceId!==d.deviceId || !Array.isArray(r.controls) ||
        typeof r.enabled!=='boolean' || typeof r.online!=='boolean' || !/^[a-f0-9]{32}$/.test(r.revision))
        throw Error('无法核对网络节点');
    return r;
}

async function loadNetwork(d,signal) {
    resetNetwork();
    text('network-readings','正在读取…');
    const target=$('network-readings');
    try {
        const {sensors}=await deviceRequest(d,'sensors.list',{},signal);
        inventories.set(d.deviceId,{sensors,hasHealth:false});
        const keys=sensors.flatMap(s=>s.signals.map(signal=>[s.id,signal.id,signal.label]));
        if (keys.length) {
            const {data}=await deviceRequest(d,'data.read',{mode:'latest'},signal);
            target.replaceChildren();
            facts(keys.map(([sensor,id,label])=>{
                const sample=data.find(s=>s.sensorId===sensor && s.signalId===id);
                const value=sample?.valid===true && sample.value!=null
                    ? [String(sample.value),sample.unit].filter(Boolean).join(' ') : '暂无有效读数';
                return [sensor==='main'?(label || id):sensor+' / '+id,value];
            }),target);
            target.append(el('small','读取于 '+new Date().toLocaleTimeString()+'，点击刷新查看最新值。'));
        } else text('network-readings','此节点没有声明可读取的信号。');
    } catch {
        inventories.delete(d.deviceId);
        text('network-readings','读数暂不可用，请刷新。');
    }
    if (!host || networkDevice!==d) return;
    try {
        const r=await networkCapabilities(d,signal);
        if (networkDevice!==d) return;
        networkCatalog=r;
        text('network-note',!r.online?'节点离线，无法操作。':!r.controls.length?'节点未声明操作。':
            !r.enabled?'此网关仅允许读取。':'操作将发送到当前节点。发送前请核对设备和参数。');
        if (!r.controls.length) return;
        const select=$('network-action');
        const empty=el('option','请选择');empty.value='';select.append(empty);
        for(const c of r.controls) {
            const option=el('option',c.label===c.id?c.id:c.label+' · '+c.id);
            option.value=c.id;
            select.append(option);
        }
        $('network-fields').hidden=false;
        networkParameter();
    } catch {
        resetNetworkControls();
        text('network-note','无法核对操作权限，请刷新。');
    }
}

function resetNetworkControls() {
    networkCatalog=null;
    $('network-action').replaceChildren();
    $('network-parameter').replaceChildren();
    text('network-range','');
    $('network-fields').hidden=$('network-fields').disabled=$('network-send').disabled=true;
}
const networkChoice=()=>networkCatalog?.controls.find(c=>c.id===$('network-action').value);
function networkParameter() {
    const c=networkChoice(), label=$('network-parameter');
    label.replaceChildren();
    label.hidden=true;
    text('network-range','');
    $('network-send').disabled=true;
    if (!c || !networkCatalog.enabled || !networkCatalog.online) return;
    if (c.valueType!=='trigger') {
        let input;
        if (c.valueType==='boolean' || c.options?.length) {
            input=el('select','');
            const empty=el('option','请选择');empty.value='';input.append(empty);
            for (const v of c.valueType==='boolean' ? ['true','false'] : c.options) {
                const option=el('option',c.valueType==='boolean' ? (v==='true'?'是（true）':'否（false）') : v);
                option.value=v;input.append(option);
            }
        } else if (c.valueType==='string') {
            input=el('input','');
            input.maxLength=256;
            input.autocomplete='off';
        } else if (c.valueType==='number' || c.valueType==='integer') {
            input=el('input','');
            input.type='number';input.step=c.valueType==='integer'?'1':'any';
            if (c.min!=null && c.max!=null) {
                input.min=c.min;input.max=c.max;
                text('network-range','范围 '+c.min+' 至 '+c.max+(c.unit?' '+c.unit:''));
            } else if (c.unit) text('network-range','单位 '+c.unit);
        } else return;
        input.id='network-value';
        label.append(document.createTextNode(c.valueType==='integer'?'参数（整数）':'参数'),input);
        label.hidden=false;
    }
    $('network-send').disabled=false;
}
$('network-action').onchange=()=>{networkResult('');networkParameter();};

function networkValue(c) {
    if (c.valueType==='trigger') return null;
    const input=$('network-value');
    if (!input || !input.value || !input.checkValidity()) return;
    if (c.valueType==='boolean') return input.value==='true';
    if (c.valueType==='string') return input.value.length<=256?input.value:undefined;
    if (c.valueType==='number' || c.valueType==='integer') {
        const n=input.valueAsNumber;
        if (Number.isFinite(n) && (c.valueType!=='integer'||Number.isSafeInteger(n))) return n;
    }
}

$('network-send').onclick=async()=>{
    const d=networkDevice,c=networkChoice(),catalog=networkCatalog;
    if (working || !d || !c || !catalog.online || !catalog.enabled || !networkPanel.open) return;
    const value=networkValue(c);
    if (value===undefined) return networkResult('请填写符合要求的参数。',true);
    const detail=value===null?'':(' · '+JSON.stringify(value)+(c.unit?' '+c.unit:''));
    if (!confirm('向 '+d.deviceId+' 发送操作？\n'+c.label+' ('+c.id+')'+detail)) return;
    await networkTask(async(device,signal)=>{
        let sent=false;
        networkResult('正在核对节点与操作权限…');
        try {
            // A reconnect invalidates the old catalogue, even for the same device ID.
            const latest=await networkCapabilities(device,signal);
            if (device!==d || networkDevice!==d || !latest.online || !latest.enabled || latest.revision!==catalog.revision ||
                !latest.controls.some(x=>x.id===c.id)) throw Error('节点或权限已变化');
            sent=true;
            networkResult('已提交，等待设备回执…');
            const result=await rpc('network.invoke',{deviceId:d.deviceId,arguments:{revision:catalog.revision,id:c.id,value}},signal);
            if (networkDevice!==d) return;
            if(result.protocol!=='fcs-gateway/1' || !/^[a-f0-9]{32}$/.test(result.requestId)) throw Error('无效回执');
            if(result.status==='confirmed') networkResult('设备已确认。请刷新读数或查看实物核实结果。');
            else if(result.status==='rejected') networkResult('设备已拒绝操作。',true);
            else throw Error('未确认');
        } catch {
            if (networkDevice!==d || !host) return;
            resetNetworkControls();
            text('network-note','请刷新后再选择操作。');
            networkResult(sent?'未收到有效确认，操作可能已执行。请核实设备状态，不会自动重试。':'节点、连接或权限已变化，未发送操作。',true);
        }
    });
};

async function openDevice(item) {
    if (working || !reachable || item.source) return;
    const d=item.record;
    focusKey=item.key;
    if (isNetwork(d)) return openNetwork(d);
    selected=d;
    pluginItems=[];
    $('plugin-id').replaceChildren();
    $('plugin-settings').value='{}';
    $('rule-json').value='{"rules":[]}';
    for (const id of ['password','ssid','plugin-file','bridge-config']) $(id).value='';
    $('networks').replaceChildren();
    $('modules').hidden=!usbAvailable(d);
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

async function showSensors(query=node){const data=await query('sensors.list');inventories.set(selected.deviceId,{...inventories.get(selected.deviceId),sensors:data.sensors});$('sensor-list').replaceChildren();for(const s of data.sensors){const line=el('div',s.model+' · '+s.id+' · '+s.driver.status);for(const enabled of [true,false]){const toggle=el('button',enabled?'启用 1 秒后台采样':'停用后台采样');toggle.disabled=!usbAvailable(selected);toggle.onclick=async()=>{if(working||!confirm('确认'+toggle.textContent+'？'))return;working=true;toggle.disabled=true;try{text('details',await node('sampling.set',{sensorId:s.id,enabled,intervalMs:1000}));}catch(e){text('details',e.message)}finally{working=false;toggle.disabled=!usbAvailable(selected)}};line.append(toggle);}$('sensor-list').append(line);}text('details',data)}
async function plugins(){const r=await node('plugin.list');pluginItems=r.plugins||[];$('plugin-id').replaceChildren();for(const p of pluginItems){const o=el('option',p.id+' · '+(p.enabled?'启用':'停用'));o.value=p.id;$('plugin-id').append(o)}$('plugin-id').onchange=()=>{$('plugin-settings').value=JSON.stringify(pluginItems.find(p=>p.id===$('plugin-id').value)?.settings||{},null,2)};$('plugin-id').onchange();text('details',r)}
button('refresh',()=>list());button('scan',()=>list(true));button('sensors',showSensors);button('plugins',plugins);button('rules',async()=>{const r=await node('rules.list');$('rule-json').value=JSON.stringify({rules:r.rules||[]},null,2);text('details',r)});
button('wifi-scan',async()=>{const r=await manage('wifi.scan');$('networks').replaceChildren();for(const n of r.networks||[]){const o=el('option','');o.value=n.ssid;$('networks').append(o)}text('details',r)});
button('wifi-save',async()=>{try{text('details',await manage('wifi.configure',{ssid:$('ssid').value,password:$('password').value}));}finally{$('password').value=''}});
button('reboot',async()=>{if(confirm('重启所选设备？'))text('details',await manage('reboot'))});
button('factory',async()=>{
    if(protectedC3(selected))return text('details','请关闭此窗口，刷新设备后在 C3 快速配对中选择「USB 交接」，核对板号并明确确认。');
    if(confirm('恢复出厂设置？将清除设备配置，请之后重新读取状态。'))text('details',await manage('factory.reset'));
});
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

// A module is a small data-only binding to a driver already on the C3.
// Keep this flow separate from trusted, executable plugin uploads.
const presets = new Map([
    ['bh1750',{name:'BH1750 光照',id:'ambient-01',addresses:[35,92],signals:['illuminance']}],
    ['sht40',{name:'SHT40 温湿度',id:'climate-01',addresses:[68],signals:['temperature','humidity']}],
    ['contact',{name:'门磁 / 按钮',id:'door-01',port:'d1',signals:['closed']}],
    ['pir',{name:'PIR 人体感应',id:'motion-01',port:'d2',signals:['motion']}]
]);
const modulePanel=$('module-panel');
const hexAddress=n=>'0x'+n.toString(16).padStart(2,'0').toUpperCase();
const gpioName=port=>port==='d1'?'D1 · GPIO5':'D2 · GPIO6';
const moduleName=m=>presets.get(m.driver).name+' · '+m.id+' · '+
    (m.port==='i2c0'?hexAddress(m.address):gpioName(m.port)+(m.activeLow?' · 低有效':' · 高有效'));
let moduleCatalog=[], bindings=[], moduleLimit=0, moduleWarning='';
const binding=()=>bindings.find(m=>m.id===$('module-selected').value);
const supportsModuleOp=command=>moduleCatalog.some(op=>op.id===command && op.state==='available' &&
    op.access===(['module.install','module.remove','sampling.set'].includes(command)?'write':'read') &&
    Array.isArray(op.transports) && op.transports.includes('usb'));

async function moduleRequest(command,args={}) {
    const d=selected;
    if (!usbAvailable(d) || !modulePanel.open) throw Error('请通过 USB 连接该设备');
    if (command!=='operations.list' && !supportsModuleOp(command))
        throw Error('固件未开放此 USB 操作，请检查设备版本');
    const reply=await rpc('node.request',{deviceId:d.deviceId,port:d.usbPort,transport:'usb',command,arguments:args});
    const r=reply.result;
    if (d!==selected || reply.transport!=='usb' || r?.protocol!=='fcs-node/2' || r.deviceId!==d.deviceId)
        throw Error('USB 连接或设备身份已变更，请重新扫描设备');
    if (r.ok!==true) {
        const code=r.error?.code;
        const hint=new Map([
            ['module_in_use','请先解除引用此模块的规则'],
            ['resource_conflict','地址或引脚已被其他模块使用'],
            ['sensor_crc','数据校验失败，请断电检查接线'],
            ['module_io','未收到有效读数，请断电检查接线、地址与模块型号'],
            ['storage_error','模块配置未能保存，请检查设备存储']
        ]).get(code);
        throw Error(hint?hint+' · '+code:code||'模块请求失败');
    }
    return r;
}

function moduleStatus(note,warning=false) {
    $('module-status').className=warning?'warn':'';
    text('module-status',note);
}

function moduleAction(id,run) {
    $(id).onclick=async()=>{
        if (working || !usbAvailable(selected)) return;
        working=true;
        controls();
        for (const name of ['module-close','module-content','module-refresh']) $(name).disabled=true;
        moduleStatus('正在读取或更新模块…');
        try { await run(); }
        catch(e) { if (modulePanel.open) moduleStatus(e.message,true); }
        finally {
            working=false;
            for (const name of ['module-close','module-content','module-refresh']) $(name).disabled=false;
            controls();
        }
    };
}
function clearModuleSelection() {
    $('module-readings').replaceChildren();
    $('module-sampling').hidden=true;
    $('module-interval').value='';
    $('module-enabled').checked=false;
}
function clearModules() {
    clearModuleSelection();
    moduleCatalog=[]; bindings=[]; moduleLimit=0; moduleWarning='';
    $('module-content').hidden=true;
    $('module-file').value='';
    $('module-id').value='';
    text('module-addresses','');
    for(const id of ['module-selected','module-driver','module-port']) $(id).replaceChildren();
}
modulePanel.oncancel=e=>{ if (working) e.preventDefault(); };
$('module-close').onclick=()=>{ if (!working) modulePanel.close(); };
modulePanel.onclose=()=>{clearModules();text('module-device','');moduleStatus('');};
$('module-selected').onchange=()=>{
    clearModuleSelection();
    moduleStatus('已选择 '+binding().id+'。可独立试读或查看采样设置。');
};

function selectPreset() {
    const driver=$('module-driver').value, p=presets.get(driver);
    $('module-file-label').hidden=!!p;
    $('module-id-label').hidden=$('module-port-label').hidden=!p;
    $('module-polarity-label').hidden=!p||!!p.addresses;
    $('module-file').value='';
    $('module-port').replaceChildren();
    $('module-id').value=p?.id||'';
    if (!p) {
        text('module-help','选择 .fcsmodule 文件。确认前不会向设备写入配置。');
        return;
    }
    text('module-port-title',p.addresses?'I²C 地址':'信号引脚');
    for (const x of p.addresses||['d1','d2'])
        $('module-port').add(new Option(p.addresses?hexAddress(x):gpioName(x),String(x)));
    if (!p.addresses) {
        $('module-port').value=p.port;
        $('module-polarity').value=driver==='contact'?'low':'high';
    }
    text('module-help',p.addresses?'同一总线上的模块须使用不同地址。':
        driver==='contact'?'干接点一端接 GND，另一端接信号引脚。已启用内部上拉。':'请将 3.3 V 数字输出接到所选引脚，并按模块规格选择有效电平。');
}
$('module-driver').onchange=selectPreset;

function checkManifest(m) {
    const p=presets.get(m?.driver);
    if (m?.protocol!=='fcs-module/1' || !p || Object.keys(m).length!==5 ||
        typeof m.id!=='string' || !/^[a-z][a-z0-9-]{0,31}$/.test(m.id) ||
        (m.id==='ambient-01'&&m.driver!=='bh1750') ||
        (p.addresses ? m.port!=='i2c0'||!p.addresses.includes(m.address)
                     : !['d1','d2'].includes(m.port)||typeof m.activeLow!=='boolean'))
        throw Error('请核对清单中的驱动、ID、地址或引脚。ID 使用小写字母开头，仅限小写字母、数字和短横线。');
    return m;
}
async function requestedModule() {
    const driver=$('module-driver').value;
    if (driver==='file') {
        const file=$('module-file').files[0];
        if (!file || !/\.fcsmodule$/i.test(file.name) || file.size>512)
            throw Error('请选择最多 512 字节的 .fcsmodule 清单');
        const raw=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
        // The schema is flat. Count members before JSON.parse collapses duplicate keys.
        if (raw.replace(/"(?:\\.|[^"\\])*"/g,'').split(':').length!==6)
            throw Error('清单必须恰好包含五个字段，不允许重复字段或额外代码');
        return checkManifest(JSON.parse(raw));
    }
    const profile={protocol:'fcs-module/1',driver,id:$('module-id').value};
    const port=$('module-port').value;
    return checkManifest(presets.get(driver)?.addresses?
        {...profile,port:'i2c0',address:Number(port)}:
        {...profile,port,activeLow:$('module-polarity').value==='low'});
}

function renderBindings(rows,preferred) {
    if (!Array.isArray(rows) || rows.length>moduleLimit) throw Error('模块数量异常，请重新读取');
    bindings=rows.map(checkManifest);
    $('module-selected').replaceChildren(...bindings.map(m=>new Option(moduleName(m),m.id)));
    if (bindings.some(m=>m.id===preferred)) $('module-selected').value=preferred;
    $('module-bound').hidden=!bindings.length;
    $('module-empty').hidden=!!bindings.length;
    $('module-add').open=!bindings.length;
    text('module-count',bindings.length+' / '+moduleLimit);
    $('module-install').disabled=!supportsModuleOp('module.install')||bindings.length>=moduleLimit;
    $('module-scan').disabled=!supportsModuleOp('module.scan');
    $('module-test').disabled=!supportsModuleOp('module.test');
    $('module-remove').disabled=!supportsModuleOp('module.remove');
    $('module-get').disabled=!supportsModuleOp('sampling.get');
    $('module-set').disabled=!supportsModuleOp('sampling.set');
    clearModuleSelection();
}
async function loadModules() {
    const preferred=binding()?.id;
    clearModules();
    const {operations}=await moduleRequest('operations.list');
    if (!Array.isArray(operations)) throw Error('无法确认 USB 操作能力');
    moduleCatalog=operations;
    if (!supportsModuleOp('module.list')) throw Error('此固件不支持硬件模块管理，请使用支持 fcs-module/1 的 C3 固件。');
    const {modules,drivers,limit,warning}=await moduleRequest('module.list');
    if (!Array.isArray(drivers)||!Number.isInteger(limit)||limit<1||limit>4) throw Error('模块目录无效');
    moduleLimit=limit;
    renderBindings(modules,preferred);
    for (const [id,p] of presets) if (drivers.includes(id)) $('module-driver').add(new Option(p.name,id));
    $('module-driver').add(new Option('导入本地清单','file'));
    selectPreset();
    $('module-content').hidden=false;
    if (warning) moduleWarning='模块配置异常，写入可能替换原有配置 · '+warning;
    moduleStatus(moduleWarning||'已读取模块。试读不会更改后台采样设置。',!!moduleWarning);
}
moduleAction('modules',async()=>{
    text('module-device',selected.deviceId+' · '+selected.usbPort);
    modulePanel.showModal();
    await loadModules();
});
moduleAction('module-refresh',loadModules);
moduleAction('module-scan',async()=>{
    text('module-addresses','');
    const {addresses}=await moduleRequest('module.scan');
    if (!Array.isArray(addresses)||addresses.some(n=>!Number.isInteger(n)||n<8||n>119))
        throw Error('I²C 地址列表无效');
    text('module-addresses',addresses.length?'已应答 · '+addresses.map(hexAddress).join('、'):'未发现应答地址');
    moduleStatus('已完成扫描，请按实物确认型号。');
});

async function changeBinding(command,args,preferred) {
    // Until confirmed, an interrupted write leaves the configuration unknown.
    $('module-content').hidden=true;
    inventories.delete(selected.deviceId);
    health.delete(selected.deviceId);
    $('sensor-list').replaceChildren();
    text('details','请重新读取传感器以确认当前配置。');
    const result=await moduleRequest(command,args);
    renderBindings(result.modules,preferred);
    if (command==='module.install' ? !bindings.some(m=>Object.keys(args.module).every(k=>m[k]===args.module[k]))
                                  : bindings.some(m=>m.id===args.sensorId))
        throw Error('模块变更未确认，请重新读取。');
    moduleWarning='';
    $('module-content').hidden=false;
    moduleStatus(command==='module.install'?'模块已安装。请试读一次，确认接线和读数。':'已卸载模块。');
    try { await showSensors(moduleRequest); }
    catch(e) { if (host) text('details','重新读取传感器失败，'+e.message); }
}
moduleAction('module-install',async()=>{
    const m=await requestedModule();
    if (![...$('module-driver').options].some(o=>o.value===m.driver)) throw Error('固件没有声明此驱动');
    for (const installed of bindings) {
        if (installed.id===m.id) throw Error('此 ID 已安装，请选择其他 ID 或先卸载旧模块。');
        if (installed.port===m.port && installed.address===m.address) throw Error('该地址或引脚已被 '+installed.id+' 占用');
    }
    if (!confirm((moduleWarning?moduleWarning+'\n':'')+'确认安装到 '+selected.deviceId+'？\n'+moduleName(m))) return moduleStatus('已取消安装。');
    await changeBinding('module.install',{module:m},m.id);
});
moduleAction('module-remove',async()=>{
    const m=binding();
    if (!confirm('确认从 '+selected.deviceId+' 卸载模块？关联订阅将失去此信号。\n'+moduleName(m)))
        return moduleStatus('已取消卸载。');
    await changeBinding('module.remove',{sensorId:m.id});
});
moduleAction('module-test',async()=>{
    const m=binding(), signals=presets.get(m.driver).signals;
    $('module-readings').replaceChildren();
    const {data,durationMs}=await moduleRequest('module.test',{sensorId:m.id});
    if (!Array.isArray(data)||data.length!==signals.length||!Number.isInteger(durationMs)||durationMs<0)
        throw Error('试读回执无效');
    const units={illuminance:'lx',temperature:'Cel',humidity:'%',closed:'1',motion:'1'};
    const cards=signals.map(id=>{
        const row=data.find(s=>s.sensorId===m.id && s.signalId===id);
        const binary=m.driver==='contact'||m.driver==='pir';
        if (!row || row.unit!==units[id] || row.valid!==true || row.fresh!==true ||
            (binary?row.valueType!=='boolean'||typeof row.value!=='boolean':row.valueType!=='number'||!Number.isFinite(row.value)))
            throw Error('没有有效的新读数，请核对接线和型号。');
        const tile=el('div','','tile');
        const value=binary?String(row.value):row.value+' '+row.unit;
        tile.append(el('small',id),el('strong',value));
        return tile;
    });
    $('module-readings').replaceChildren(...cards);
    moduleStatus(m.id+' 试读成功 · '+durationMs+' ms');
});
moduleAction('module-get',async()=>{
    const sensorId=binding().id;
    $('module-sampling').hidden=true;
    const sample=(await moduleRequest('sampling.get',{sensorId})).sampling?.find(s=>s.sensorId===sensorId);
    if (!sample || sample.supported===false || typeof sample.enabled!=='boolean' || !Number.isInteger(sample.intervalMs))
        throw Error('无法读取该模块的采样设置。');
    $('module-enabled').checked=sample.enabled;
    $('module-interval').value=sample.intervalMs;
    $('module-sampling').hidden=false;
    moduleStatus(sensorId+' · 已读取采样设置。');
});
moduleAction('module-set',async()=>{
    const sensorId=binding().id, enabled=$('module-enabled').checked, intervalMs=$('module-interval').valueAsNumber;
    if (!Number.isInteger(intervalMs)||intervalMs<200||intervalMs>86400000)
        throw Error('采样周期必须为 200 至 86400000 毫秒的整数。');
    if (!confirm('确认'+(enabled?'启用':'停用')+' '+sensorId+' 的后台采样，周期 '+intervalMs+' 毫秒？'))
        return moduleStatus('已取消保存。');
    const response=await moduleRequest('sampling.set',{sensorId,enabled,intervalMs});
    if (!response.sampling?.some(s=>s.sensorId===sensorId&&s.enabled===enabled&&s.intervalMs===intervalMs))
        throw Error('采样设置未确认，请重新读取。');
    health.delete(selected.deviceId);
    moduleStatus(sensorId+' · 采样设置已确认。');
});

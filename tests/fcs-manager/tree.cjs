// Browser regression for the shared manager. Inputs are test fixtures, not device commands.
const fs = require('node:fs');
const assert = require('node:assert/strict');

module.exports = async function testGatewayTree(browser) {
    const page = await browser.newPage();
    const errors = [], calls = [], base = 'http://127.0.0.1:18765';
    const injection = '<img src=x onerror=alert(1)>';
    const gateway = {gatewayId:'gw-local',name:'Main',location:'Home',status:'online',cpuPercent:0,
        workingSetBytes:1048576,privateBytes:2097152,uptimeSeconds:62,subscriptionSignals:1,
        subscriptionDevices:1,totalDevices:2,onlineDevices:2,platform:'windows',version:'1'};
    const devices = [
        {deviceId:'desk',name:injection,location:'Home / Office',status:'online',usbPort:'COM7'},
        {deviceId:'ext-shared-child',name:'Shared',transport:'adapter',adapterId:'leaf',
            adapterKind:'gateway',status:'online',location:'Studio',lux:124}
    ];
    const mounts = [
        {adapterId:'parent',gatewayId:'gw-parent',parentId:'gw-local',name:'Parent',status:'online'},
        {adapterId:'leaf',gatewayId:'gw-leaf',parentId:'gw-parent',name:'Leaf',status:'online'}
    ];
    let available=true, labelsAvailable=true, mountControl, rejectControl=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.route(base+'/**', async route=>{
        const req=route.request();
        if (req.method()==='GET') {
            const js=req.url()===base+'/manager.js';
            return route.fulfill({contentType:js?'text/javascript':'text/html',
                body:fs.readFileSync('tools/fcs-manager/manager.'+(js?'js':'html'))});
        }
        assert.equal(req.headers().authorization,'Bearer local-fixture');
        const q=JSON.parse(req.postData());
        calls.push(q);
        let response;
        switch (q.operation) {
            case 'manager.capabilities':
                response={managerVersion:1,platform:'windows',capabilities:{gatewayTree:true,
                    scriptsList:true,usbManagement:true},limitations:'Local',scriptCommand:'example'};
                break;
            case 'gateway.snapshot':
                if(!available)return route.fulfill({status:503,json:{error:'unreachable'}});
                response={gateway,mounts,devices,labelsAvailable,mountControl};
                break;
            case 'gateway.controlOrder':
                response=rejectControl?{error:'revision_conflict'}:{saved:true,revision:mountControl.revision+1};
                break;
            case 'gateway.label':
                assert.deepEqual(q.arguments,{kind:'device',id:'desk',name:'Desk',location:'Home / Desk'});
                Object.assign(devices[0],{name:q.arguments.name,location:q.arguments.location});
                response={saved:true};
                break;
            case 'node.request': {
                assert.equal(q.deviceId,'desk');
                const result={ok:true,deviceId:q.deviceId,protocol:'fcs-node/2'};
                if(q.command==='node.info')result.software={operations:['gateway.snapshot']};
                else if(q.command==='sensors.list')result.sensors=[{id:'ambient-01',model:'BH1750',
                    signals:[{id:'illuminance',unit:'lx',valueType:'number'}]}];
                else if(q.command==='gateway.snapshot')result.extensions={'fcs.gateway':{
                    health:{uptimeMs:123456,heapFreeBytes:40960,freeBytes:123456},sampling:{enabled:true,intervalMs:1000},
                    services:{pluginsEnabled:1,rulesEnabled:2,safeMode:false},
                    bridge:{role:'bridge',running:true,children:[{id:'ble-1',status:'ready'}]}}};
                else throw Error('Unexpected device command');
                response={result};
                break;
            }
            default: throw Error('Unexpected operation '+q.operation);
        }
        await route.fulfill({json:{protocol:'fcs-gateway/1',...response}});
    });
    try {
        await page.goto(base+'/#local-fixture');
        const info = page.locator('#info');
        await info.filter({hasText:'1.0 MiB'}).waitFor();
        assert.match(await info.textContent(),/0%/);
        assert.equal(calls.filter(c=>c.operation==='node.request').length,0);
        assert.equal(await page.locator('#tree img').count(),0);
        assert.ok(await page.locator('#edit-control').isHidden());
        const choose = name=>page.locator('#tree .node').filter({hasText:name}).first().click();
        const action = async id=>{
            await page.locator('#'+id).click();
            await page.waitForFunction(()=>!document.querySelector('#refresh').disabled);
        };
        const a={gatewayId:'gw-'+'1'.repeat(32),role:'primary',actions:['wol.send','sampling.set']};
        const b={gatewayId:'gw-'+'2'.repeat(32),role:'standby',actions:['wol.send']};
        mountControl={revision:3,paused:false,parents:[a,b]};
        await action('refresh');
        assert.ok((await info.textContent()).includes(a.gatewayId));
        await action('edit-control');
        const rows=page.locator('#control-parents li');
        assert.equal(await rows.count(),2);
        assert.match(await rows.first().textContent(),/当前主控.*唤醒电脑.*调整采样/);
        assert.ok(await rows.first().getByRole('button',{name:/上移/}).isDisabled());
        await rows.first().getByRole('button',{name:/下移/}).click();
        assert.match(await rows.last().textContent(),/当前主控/);
        await page.locator('#cancel-control').click();
        const writes=()=>calls.filter(c=>c.operation==='gateway.controlOrder');
        assert.equal(writes().length,0);
        await action('edit-control');
        assert.match(await rows.first().textContent(),/当前主控/);
        await rows.last().getByRole('button',{name:/上移/}).click();
        await page.locator('#control-paused').check();
        rejectControl=true;
        await action('save-control');
        assert.match(await page.locator('#control-error').textContent(),/revision_conflict/);
        assert.ok(await page.locator('#control-paused').isChecked());
        rejectControl=false;
        await action('save-control');
        assert.equal(writes().length,2);
        assert.deepEqual(writes()[1].arguments,{revision:3,paused:true,order:[b.gatewayId,a.gatewayId]});
        await action('refresh');
        assert.ok(await page.locator('#edit-control').isDisabled());
        assert.match(await info.textContent(),/设置待确认/);
        mountControl={revision:4,paused:true,parents:[b,{...a,role:'offline'}]};
        await action('refresh');
        assert.match(await info.textContent(),/已暂停父网关操作/);
        assert.ok(await page.locator('#edit-control').isEnabled());
        await choose(injection);
        assert.ok(await page.locator('#edit-control').isHidden());
        await action('edit-label');
        await page.locator('#label-name').fill('Desk');
        await page.locator('#label-location').fill('Home / Desk');
        await action('save-label');
        await page.locator('#by-place').click();
        await page.locator('#trail').filter({hasText:'Home / Desk'}).waitFor();
        await action('load-sensors');
        await action('read-health');
        assert.match(await page.locator('#inventory').textContent(),/40.0 KiB/);
        assert.match(await page.locator('#inventory').textContent(),/ble-1/);
        await page.locator('#search').fill('illuminance');
        await choose('illuminance');
        assert.match(await info.textContent(),/ambient-01/);
        assert.equal(await page.locator('#tree').getByText('Shared',{exact:true}).count(),0);
        await page.locator('#search').clear();
        await page.locator('#by-link').click();
        await choose('Shared');
        assert.match(await page.locator('#trail').textContent(),/Parent.*Leaf/);
        assert.equal(await page.locator('.manage-device').count(),1);
        assert.match(await info.textContent(),/124 lx/);
        mounts[0].status='offline';
        await action('refresh');
        assert.equal(await page.locator('#node-state').textContent(),'状态未知');
        assert.doesNotMatch(await info.textContent(),/124 lx/);
        await page.locator('#by-place').click();
        assert.equal(await page.locator('#node-state').textContent(),'状态未知');
        await page.locator('#by-link').click();
        await choose('Desk');
        assert.equal(await page.locator('#node-state').textContent(),'在线');
        available=false;
        await action('refresh');
        assert.equal(await page.locator('#node-state').textContent(),'状态未知');
        assert.ok(await page.locator('.manage-device').isDisabled());
        available=true;labelsAvailable=false;
        await action('refresh');
        assert.equal(await page.locator('#node-state').textContent(),'在线');
        assert.ok(await page.locator('#edit-label').isHidden());
        await page.locator('#disconnect').click();
        assert.equal(await page.locator('#tree').textContent(),'');
        assert.equal(await rows.count(),0);
        assert.deepEqual(errors,[]);
    } finally { await page.close(); }
};


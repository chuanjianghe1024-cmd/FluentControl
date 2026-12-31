const fs=require('node:fs');
const assert=require('node:assert/strict');

// No physical devices or user data are involved. In particular, a confirmed
// result must not be mistaken for an observed change to a reading.
module.exports=async function testNetworkNodes(browser) {
    const page=await browser.newPage({viewport:{width:390,height:800}});
    const calls=[],errors=[],base='http://127.0.0.1:18765';
    const devices=['ext-net-workshop','ext-net-bell','ext-net-monitor'].map(deviceId=>({
        deviceId,transport:'adapter',adapterKind:'network',status:'online'
    }));
    const controls=[
        {id:'power',label:'供电',valueType:'boolean'},
        {id:'speed',label:'风速',valueType:'integer',min:0,max:3},
        {id:'offset',label:'偏差',valueType:'number',min:-3,max:3,unit:'°C'},
        {id:'mode',label:'模式',valueType:'string',options:['day','night']},
        {id:'message',label:'文字',valueType:'string'},
        {id:'bell',label:'响铃',valueType:'trigger'}
    ];
    let enabled=true,online=true,revision='a'.repeat(32),status='confirmed',wrongDevice=false;
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(5000);
    await page.route(base+'/**',async route=>{
        const req=route.request();
        if(req.method()==='GET') {
            const js=req.url()===base+'/manager.js';
            return route.fulfill({contentType:js?'text/javascript':'text/html',
                body:fs.readFileSync('tools/fcs-manager/manager.'+(js?'js':'html'))});
        }
        assert.equal(req.headers().authorization,'Bearer fixture');
        const q=JSON.parse(req.postData());
        calls.push(q);
        let response;
        switch(q.operation) {
            case 'manager.capabilities':
                response={managerVersion:1,platform:'linux-host',capabilities:{gatewayTree:true,nodeConfiguration:true}};
                break;
            case 'gateway.snapshot':
                response={gateway:{gatewayId:'gw-1',status:'online'},devices}; break;
            case 'node.request': {
                const result={protocol:'fcs-node/2',deviceId:q.deviceId,ok:true};
                if(q.command==='sensors.list') result.sensors=q.deviceId==='ext-net-bell'?[]:[
                    {id:'main',model:'network',signals:[{id:'temperature',unit:'°C'},{id:'label'},{id:'inactive'}]}];
                else if(q.command==='data.read') {
                    assert.equal(q.arguments.mode,'latest');
                    assert.notEqual(q.deviceId,'ext-net-bell');
                    result.data=[
                        {sensorId:'main',signalId:'temperature',value:0,unit:'°C',valid:true},
                        {sensorId:'main',signalId:'label',value:'<img src=x>',valid:true},
                        {sensorId:'main',signalId:'inactive',value:999,valid:false}];
                } else throw Error('Unexpected read '+q.command);
                response={result};break;
            }
            case 'network.controls':
                response={deviceId:wrongDevice?'ext-net-wrong':q.deviceId,enabled,online,revision,
                    controls:q.deviceId==='ext-net-monitor'?[]:q.deviceId==='ext-net-bell'?[controls[5]]:controls};
                break;
            case 'network.invoke':
                if(status==='disconnected')return route.abort();
                response={status,requestId:'f'.repeat(32)};break;
            default: throw Error('Unexpected operation '+q.operation);
        }
        await route.fulfill({json:{protocol:'fcs-gateway/1',...response}});
    });
    const panel=page.locator('#network-panel'),result=page.locator('#network-result'),note=page.locator('#network-note');
    const action=page.locator('#network-action'),send=page.locator('#network-send'),value=page.locator('#network-value');
    const invokes=()=>calls.filter(x=>x.operation==='network.invoke');
    const refresh=async()=>{
        await page.locator('#network-refresh').click();
        await page.locator('#network-refresh:enabled').waitFor();
    };
    async function invoke(id,input,expected) {
        const n=invokes().length;
        await action.selectOption(id);
        if(input!=null) {
            if(['power','mode'].includes(id))await value.selectOption(input);
            else await value.fill(input);
        }
        page.once('dialog',dlg=>dlg.accept());
        await send.click();
        await result.filter({hasText:expected}).waitFor();
        assert.equal(invokes().length,n+1);
        return invokes().at(-1);
    }
    try {
        await page.goto(base+'/#fixture');
        await page.locator('.node').filter({hasText:'ext-net-workshop'}).click();
        assert.equal(await page.locator('#open-network').isVisible(),true);
        assert.equal(calls.some(q=>q.operation==='network.controls'),false);
        await page.locator('#open-network').click();
        await action.waitFor();
        const readings=await page.locator('#network-readings').textContent();
        assert.match(readings,/0 °C/);
        assert.match(readings,/<img src=x>/);
        assert.doesNotMatch(readings,/999/);
        assert.equal(await panel.locator('img').count(),0);
        assert.equal(await send.isDisabled(),true);
        await action.selectOption('speed');
        await value.fill('1.2');await send.click();
        await result.filter({hasText:'参数'}).waitFor();
        await value.fill('4');await send.click();
        await value.fill('2');
        page.once('dialog',dlg=>dlg.dismiss());await send.click();
        assert.equal(invokes().length,0);
        for(const [id,input,expected] of [['power','false',false],['speed','0',0],['offset','-1.5',-1.5],
            ['mode','night','night'],['message','你好','你好']]) {
            const sent=await invoke(id,input,'设备已确认');
            assert.deepEqual(sent,{operation:'network.invoke',deviceId:'ext-net-workshop',arguments:{revision,id,value:expected}});
        }
        assert.match(await page.locator('#network-readings').textContent(),/0 °C/);
        const n=invokes().length;
        revision='b'.repeat(32);
        await action.selectOption('bell');
        page.once('dialog',dlg=>dlg.accept());await send.click();
        await result.filter({hasText:'未发送操作'}).waitFor();
        assert.equal(invokes().length,n);
        assert.equal(await send.isDisabled(),true);
        enabled=false;await refresh();
        await note.filter({hasText:'仅允许读取'}).waitFor();
        assert.equal(await action.isDisabled(),true);
        enabled=true;online=false;await refresh();
        await note.filter({hasText:'离线'}).waitFor();
        assert.equal(await send.isDisabled(),true);
        online=true;wrongDevice=true;await refresh();
        await note.filter({hasText:'无法核对'}).waitFor();
        assert.equal(await send.isDisabled(),true);
        wrongDevice=false;await page.locator('#network-close').click();
        await page.locator('.manage-device').nth(1).click();
        await page.locator('#network-readings').filter({hasText:'没有声明'}).waitFor();
        assert.equal(await result.textContent(),'');
        status='rejected';
        const bell=await invoke('bell',null,'设备已拒绝');
        assert.equal(bell.arguments.value,null);
        assert.equal(bell.deviceId,'ext-net-bell');
        assert.equal(await value.count(),0);
        status='unconfirmed';await invoke('bell',null,'不会自动重试');
        await refresh();status='disconnected';await invoke('bell',null,'不会自动重试');
        assert.equal(await send.isDisabled(),true);
        await page.locator('#network-close').click();
        await page.locator('.manage-device').nth(2).click();
        await note.filter({hasText:'未声明操作'}).waitFor();
        assert.equal(await send.isVisible(),false);
        assert.equal(invokes().length,n+3);
        assert.equal(await page.locator('#remove-node').isVisible(),false);
        assert.deepEqual(errors,[]);
        console.log('Network nodes: typed actions, explicit confirmation, revision changes, read-only and offline nodes, unknown outcomes passed');
    }finally{await page.close();}
};

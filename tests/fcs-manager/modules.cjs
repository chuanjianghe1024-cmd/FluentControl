// Exercise the browser-to-USB contract without touching a serial port.
const fs=require('node:fs');
const assert=require('node:assert/strict');

module.exports=async function testModules(browser) {
    const page=await browser.newPage({viewport:{width:390,height:760}});
    const base='http://127.0.0.1:18765', errors=[], calls=[];
    const light={protocol:'fcs-module/1',id:'ambient-01',driver:'bh1750',port:'i2c0',address:35};
    const climate={...light,id:'climate-01',driver:'sht40',address:68};
    const contact={protocol:'fcs-module/1',id:'door-01',driver:'contact',port:'d1',activeLow:true};
    const modules=[light];
    let legacy=true, broken=false, transport='usb';
    const commands=['sensors.list','module.list','module.scan','module.test','module.install','module.remove','sampling.get','sampling.set'];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route(base+'/**',async route=>{
        const req=route.request();
        if(req.method()==='GET'){
            const js=req.url()===base+'/manager.js';
            return route.fulfill({contentType:js?'text/javascript':'text/html',
                body:fs.readFileSync('tools/fcs-manager/manager.'+(js?'js':'html'))});
        }
        const q=JSON.parse(req.postData()), response={protocol:'fcs-gateway/1'};
        if(q.operation==='manager.capabilities')Object.assign(response,{managerVersion:1,platform:'windows',
            capabilities:{usbManagement:true},limitations:'Local',scriptCommand:'fixture'});
        else if(q.operation==='list')response.devices=[
            {deviceId:'board',usbPort:'COM9',ip:'192.168.1.42',status:'online'},
            {deviceId:'wireless',ip:'192.168.1.43',status:'online'}
        ];
        else if(q.operation==='node.request'){
            calls.push(q);
            const frame={ok:true,protocol:'fcs-node/2',deviceId:q.deviceId};
            const args=q.arguments;
            switch(q.command){
                case 'sensors.list':
                    frame.sensors=modules.map(m=>({id:m.id,model:m.driver,signals:[],driver:{status:'ready'}}));
                    break;
                case 'operations.list':
                    frame.operations=legacy?[]:commands.map(id=>({id,state:'available',transports:['usb'],
                        access:['module.install','module.remove','sampling.set'].includes(id)?'write':'read'}));
                    break;
                case 'module.list':
                    Object.assign(frame,{modules,drivers:['bh1750','sht40','contact','pir'],limit:4});
                    break;
                case 'module.scan': frame.addresses=[35,68];break;
                case 'module.install': modules.push(args.module);frame.modules=modules;break;
                case 'module.remove': modules.splice(modules.findIndex(m=>m.id===args.sensorId),1);frame.modules=modules;break;
                case 'module.test': {
                    if(broken){frame.ok=false;frame.error={code:'sensor_crc'};break;}
                    frame.durationMs=13;
                    const rows=args.sensorId===light.id?[['illuminance',240,'lx']]:
                        args.sensorId===contact.id?[['closed',false,'1']]:[['temperature',22.25,'Cel'],['humidity',57,'%']];
                    frame.data=rows.map(([signalId,value,unit])=>({sensorId:args.sensorId,signalId,valueType:typeof value,
                        value,unit,valid:true,fresh:true,status:'ready',sequence:2,uptimeMs:50,extensions:{}}));
                    break;
                }
                case 'sampling.get': frame.sampling=[{sensorId:args.sensorId,enabled:false,intervalMs:1000,supported:true}];break;
                case 'sampling.set': frame.sampling=[args];break;
                default: throw Error(q.command);
            }
            Object.assign(response,{result:frame,transport});
        } else throw Error(q.operation);
        await route.fulfill({json:response});
    });
    try {
        const get=id=>page.locator('#'+id);
        const count=command=>calls.filter(q=>q.command===command).length;
        const action=async(id,approval)=>{
            if (approval!==undefined) page.once('dialog',d=>approval?d.accept():d.dismiss());
            await get(id).click();
            await page.waitForFunction(()=>!document.getElementById('module-content').disabled);
        };
        const status=()=>get('module-status').textContent();
        await page.goto(base+'/#local');
        await page.locator('.manage-device').first().click();
        await get('details').filter({hasText:'ambient-01'}).waitFor();
        await action('modules');
        assert.match(await status(),/不支持/);
        assert.ok(await get('module-content').isHidden());
        assert.equal(count('module.list'),0);

        legacy=false;transport='lan';
        await action('module-refresh');
        assert.match(await status(),/身份已变更/);
        assert.equal(count('module.list'),0);
        transport='usb';
        await action('module-refresh');
        assert.equal(await get('module-selected').inputValue(),'ambient-01');
        await action('module-test');
        assert.match(await get('module-readings').textContent(),/240 lx/);
        await page.locator('#module-add summary').click();
        await action('module-scan');
        assert.match(await get('module-addresses').textContent(),/0x23.*0x44/);
        assert.equal(count('module.install'),0);
        await action('module-install');
        assert.match(await status(),/已安装/);
        await get('module-driver').selectOption('sht40');
        await action('module-install',false);
        assert.equal(count('module.install'),0);
        await action('module-install',true);
        assert.deepEqual(modules,[light,climate]);
        assert.equal(await get('module-selected').inputValue(),climate.id);
        await action('module-test');
        assert.match(await get('module-readings').textContent(),/22.25 Cel.*57 %/);
        assert.match(await status(),/13 ms/);
        broken=true;
        await action('module-test');
        assert.equal(await get('module-readings').textContent(),'');
        assert.match(await status(),/sensor_crc/);
        broken=false;
        await action('module-get');
        await get('module-enabled').check();
        await get('module-interval').fill('5000');
        await action('module-set',true);
        assert.deepEqual(calls.at(-1).arguments,{sensorId:climate.id,enabled:true,intervalMs:5000});
        await page.locator('#module-add summary').click();
        await get('module-driver').selectOption('file');
        const upload=raw=>get('module-file').setInputFiles({name:'door.fcsmodule',mimeType:'application/json',buffer:Buffer.from(raw)});
        for(const raw of ['x'.repeat(513),JSON.stringify({...contact,code:'x'}),JSON.stringify(contact).replace('{','{"id":"evil",')]){
            await upload(raw);
            await action('module-install');
            assert.equal(count('module.install'),1);
        }
        await upload(JSON.stringify(contact));
        await action('module-install',true);
        assert.deepEqual(modules,[light,climate,contact]);
        await action('module-test');
        assert.match(await get('module-readings').textContent(),/closed.*false/);
        await action('module-remove',false);
        assert.equal(count('module.remove'),0);
        await action('module-remove',true);
        assert.deepEqual(modules,[light,climate]);
        assert.ok(await get('module-panel').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
        for(const q of calls.slice(1)){
            assert.equal(q.transport,'usb');assert.equal(q.port,'COM9');assert.equal(q.deviceId,'board');
        }
        await action('module-close');
        await get('sensor-list').filter({hasText:'climate-01'}).waitFor();
        assert.doesNotMatch(await get('sensor-list').textContent(),/door-01/);
        await get('close-detail').click();
        await page.locator('.manage-device').nth(1).click();
        await get('device-title').filter({hasText:'wireless'}).waitFor();
        assert.ok(await get('modules').isHidden());
        assert.deepEqual(errors,[]);
    } finally {await page.close();}
};

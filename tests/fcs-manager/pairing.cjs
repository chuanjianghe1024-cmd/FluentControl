const fs=require('node:fs');
const assert=require('node:assert/strict');

module.exports=async function pairing(browser) {
    const page=await browser.newPage({viewport:{width:390,height:844}});
    const calls=[],errors=[],base='http://127.0.0.1:18768';
    const deviceId='c3-bh1750-010203040506',port='COM4';
    const ownershipId='a'.repeat(32),readerId='b'.repeat(32);
    let state='empty',discoveryEnabled=false,reject=false,imported=false,reclaimPin;
    const resetPin='c'.repeat(64),setupPassword='ABC23456HJ',gatewayPassword='e'.repeat(20);
    const devices=[{deviceId,usbPort:port,status:'online',transport:'usb'},
        {deviceId:'c3-bh1750-060504030201',status:'online',transport:'lan'},
        {deviceId:'another-board',usbPort:'COM1',status:'online'}];
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(6000);
    await page.route(base+'/**',async route=>{
        const request=route.request();
        if(request.method()==='GET') {
            const js=request.url().endsWith('manager.js');
            return route.fulfill({contentType:js?'text/javascript':'text/html',
                body:fs.readFileSync('tools/fcs-manager/manager.'+(js?'js':'html'))});
        }
        assert.equal(request.headers().authorization,'Bearer local-test');
        const q=JSON.parse(request.postData());
        calls.push(q);
        let r={protocol:'fcs-gateway/1'};
        if(q.operation==='manager.capabilities')Object.assign(r,{managerVersion:1,platform:'windows',
            capabilities:{usbPairing:true,usbDiscovery:true,usbManagement:true},limitations:'USB'});
        else if(q.operation==='list')r.devices=devices;
        else if(q.operation==='access.import'){
            assert.equal(q.deviceId,devices[1].deviceId);
            assert.equal(JSON.parse(q.arguments.content).deviceId,q.deviceId);
            imported=true;
            Object.assign(devices[1],{ip:'192.168.1.7',controlAllowed:true,ownershipId,readerId});
            r.pairing={state:'imported'};
        } else if(q.operation==='access.mobile'){
            assert.ok(imported);
            assert.equal(q.deviceId,devices[1].deviceId);
            assert.deepEqual(q.arguments,{ownershipId,readerId});
            r.pairing={state:'mobile'};
        }
        else {
            assert.equal(q.deviceId,deviceId);assert.equal(q.port,port);
            if(q.operation==='usb.clear') {
                assert.deepEqual(q.arguments,{confirm:'ERASE '+deviceId,resetPin});
                return route.fulfill({json:{pairing:{state:'cleared',setupPassword,apSsid:'FC-WO-A35-JU',nameIndex:1}}});
            } else if(q.operation==='usb.gateway'){
                const {action}=q.arguments;
                assert.deepEqual(q.arguments,{ownershipId,readerId,action});
                assert.ok(['show','enable','disable'].includes(action));
                return route.fulfill({json:{pairing:{state:'gateway',gatewaySsid:'FC-WO-PNY-JU',nameIndex:1,
                    gatewayEnabled:action==='enable',gatewayActive:false,...action==='show'?{gatewayPassword}:{}}}});
            } else if(q.operation==='usb.claim') {
                assert.deepEqual(q.arguments,reclaimPin?{confirm:'RECLAIM '+deviceId,reclaimPin}:{confirm:'CLAIM '+deviceId});
                if(reject)return route.abort();
                state='owner';
            } else if(q.operation==='usb.discovery') {
                assert.deepEqual(q.arguments,{ownershipId,readerId,enabled:true});
                discoveryEnabled=true;
            } else if(q.operation==='usb.mobile') {
                assert.deepEqual(q.arguments,{ownershipId,readerId});
                return route.fulfill({json:{pairing:{state:'mobile'}}});
            } else assert.equal(q.operation,'usb.probe');
            r.pairing=state==='owner'?{state,ownershipId,readerId,discoveryEnabled,resetPin}:{state,reclaimPin};
        }
        return route.fulfill({json:r});
    });
    try {
        await page.goto(base+'/#local-test');
        const quick=page.locator('#quick-devices');
        const claim=quick.getByText('确认认领到本机');
        const count=operation=>calls.filter(q=>q.operation===operation).length;
        await claim.waitFor();
        assert.equal(count('usb.probe'),1);
        assert.equal(count('usb.claim'),0);
        assert.match(await quick.innerText(),/COM4/);
        for(const [next,description] of [['reader','读者凭据'],['foreign','设备已有机主'],['legacy','旧配置需要清空'],
            ['stale','本机仍有旧凭据'],['unsupported','未识别到'],['unverified','无法验证设备']]){
            state=next;
            await page.locator('#refresh').click();
            await quick.getByText(description,{exact:false}).waitFor();
            assert.equal(await quick.locator('button').count(),0);
        }
        assert.equal(count('usb.claim'),0);
        reject=true;state='empty';
        await page.locator('#refresh').click();
        await claim.click();
        await quick.getByText('无法确认认领',{exact:false}).waitFor();
        assert.equal(count('usb.claim'),1);
        assert.equal(await quick.locator('button').count(),0);
        reject=false;
        await page.locator('#refresh').click();
        await claim.click();
        await quick.getByRole('button',{name:'手机配对'}).waitFor();
        assert.equal(count('usb.claim'),2);
        assert.equal(count('usb.mobile'),0);
        assert.equal(count('usb.discovery'),0);
        await quick.getByRole('button',{name:'手机配对'}).click();
        await quick.getByText('FCS-Mobile-Quick.exe',{exact:false}).waitFor();
        assert.equal(count('usb.mobile'),1);
        page.once('dialog',dialog=>dialog.dismiss());
        await quick.getByText('开启开机提示').click();
        assert.equal(count('usb.discovery'),0);
        page.once('dialog',dialog=>dialog.accept());
        await quick.getByText('开启开机提示').click();
        await quick.getByText('关闭开机提示').waitFor();
        assert.equal(count('usb.discovery'),1);
        await quick.locator('summary').filter({hasText:'网关热点'}).click();
        assert.equal(count('usb.gateway'),0);
        page.once('dialog',dialog=>dialog.dismiss());
        await quick.getByText('开启网关热点').click();
        assert.equal(count('usb.gateway'),0);
        page.once('dialog',dialog=>dialog.accept());
        await quick.getByText('开启网关热点').click();
        await quick.getByText('192.168.8.x',{exact:false}).waitFor();
        assert.ok(!(await page.content()).includes(gatewayPassword));
        page.once('dialog',dialog=>dialog.accept());
        await quick.getByText('关闭网关热点').click();
        await quick.getByText('FC-WO-PNY-JU · 已关闭').waitFor();
        await quick.getByText('查看网关密码').click();
        await page.locator('#hotspot-secret[open]').waitFor();
        assert.equal(await page.locator('#hotspot-password').textContent(),gatewayPassword);
        await page.locator('#hotspot-close').click();
        assert.ok(!(await page.content()).includes(gatewayPassword));
        assert.equal(count('usb.gateway'),3);
        assert.equal(count('usb.clear'),0);
        const handover=quick.getByText('USB 交接');
        await handover.click();
        page.once('dialog',dialog=>dialog.accept('wrong-board'));
        await quick.getByText('清空板上用户数据').click();
        assert.equal(count('usb.clear'),0);
        page.once('dialog',async dialog=>{
            page.once('dialog',warning=>warning.accept());
            await dialog.accept(deviceId);
        });
        await quick.getByText('清空板上用户数据').click();
        await page.locator('#reset-secret[open]').waitFor();
        assert.equal(await page.locator('#reset-ssid').textContent(),'FC-WO-A35-JU');
        assert.equal(await page.locator('#reset-password').textContent(),setupPassword);
        assert.equal(count('usb.clear'),1);
        await page.locator('#secret-close').click();
        assert.ok(!(await page.content()).includes(setupPassword));
        state='stale';reclaimPin='f'.repeat(64);
        await page.locator('#refresh').click();
        const reclaim=quick.getByRole('button',{name:'USB 重新认领'});
        await reclaim.waitFor();
        assert.equal(count('usb.claim'),2);
        assert.ok(!(await page.content()).includes(reclaimPin));
        page.once('dialog',dialog=>dialog.accept('wrong-board'));
        await reclaim.click();
        assert.equal(count('usb.claim'),2);
        page.once('dialog',dialog=>dialog.accept(deviceId));
        await reclaim.click();
        await quick.getByRole('button',{name:'手机配对'}).waitFor();
        assert.equal(count('usb.claim'),3);
        assert.equal(count('usb.clear'),1);
        assert.equal(count('access.import'),0);
        await page.locator('#owner-file').setInputFiles({name:'owner.json',mimeType:'application/json',
            buffer:Buffer.from(JSON.stringify({deviceId:devices[1].deviceId,ownerKey:'private-fixture'}))});
        await page.locator('#owner-import').click();
        await page.locator('#quick-lan button').waitFor();
        assert.equal(count('access.import'),1);
        assert.equal(await page.locator('#owner-file').inputValue(),'');
        assert.ok(!(await page.content()).includes('private-fixture'));
        await page.locator('#quick-lan button').click();
        await page.locator('#owner-result').getByText('FCS-Mobile-Quick.exe',{exact:false}).waitFor();
        assert.equal(count('access.mobile'),1);
        await page.locator('#disconnect').click();
        assert.equal(await quick.innerText(),'');
        assert.deepEqual(errors,[]);
        console.log('USB quick pairing: explicit local claim, mobile scope, discovery opt-in and fail-closed states passed');
    } finally {await page.close();}
};

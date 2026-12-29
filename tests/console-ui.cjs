const {chromium}=require('playwright');
const {spawn}=require('child_process');
const assert=require('node:assert/strict'),path=require('node:path');
const out=process.env.AGENTHUB_SCREENSHOTS;
async function main(){
const server=spawn(process.env.PYTHON || (process.platform==='win32'?'python':'python3'),['-Bu','-c',[
'import sys,tempfile,threading',
'from pathlib import Path',
'from agenthub.console import demo_book,make_server',
'with tempfile.TemporaryDirectory() as home, make_server(demo_book(Path(home))) as s:',
'    t=threading.Thread(target=s.serve_forever,daemon=True);t.start()',
'    print("http://"+s.host+"/#"+s.auth.decode().split()[1],flush=True)',
'    sys.stdin.readline();s.shutdown();t.join()'].join('\n')],{windowsHide:true,stdio:['pipe','pipe','inherit']});
let browser,p;
try{
 const url=await new Promise((ok,no)=>{server.stdout.once('data',d=>ok(String(d).trim()));server.once('exit',c=>no(Error('early exit '+c)));});
 browser=await chromium.launch({executablePath:process.env.TEST_BROWSER,headless:true});
 p=await browser.newPage({viewport:{width:1320,height:825}});
 console.log('Headless Chromium engine',browser.version());const errors=[];
 p.on('pageerror',e=>errors.push(String(e)));
 p.setDefaultTimeout(3200);
 const button=(name,where=p)=>where.getByRole('button',{name,exact:true});
 const modal=p.getByRole('dialog');
 const shot=async name=>out&&p.screenshot({path:path.join(out,name+'.png'),fullPage:true});
 const row=name=>p.locator('.row:not(.heading)').filter({hasText:name});
 await p.goto(url);await row('架构设计').waitFor();
 assert(!p.url().includes('#'));await shot('directory');
 await button('添加会话').click();
 await modal.locator('select').selectOption({index:1});
 await modal.locator('.candidate').first().click();
 await shot('add');
 await modal.getByLabel('通信名称').fill('联合测试');
 await button('确认登记').click();await row('联合测试').waitFor();
 assert((await row('联合测试').innerText()).includes('无主动发信权'));
 const address=await row('联合测试').locator('.address').innerText();
 console.log('PASS manual selection and no grants');
 await button('详情',row('联合测试')).click();await modal.getByLabel('通信名称').fill('新名称');
 await button('保存名称').click();await row('新名称').waitFor();
 assert.equal(await row('新名称').locator('.address').innerText(),address);
 await button('详情',row('新名称')).click();await button('设置通信授权').click();
 const opt=modal.locator('select').last().locator('option').filter({hasText:'架构设计'});
 await modal.locator('select').last().selectOption(await opt.getAttribute('value'));
 await modal.getByRole('checkbox').first().check();
 await shot('permissions');
 await button('保存授权').click();await row('新名称').getByText('1 个联系人').waitFor();
 await button('通信授权').click();await row('新名称').waitFor();await button('管理',row('新名称')).click();
 await modal.getByRole('checkbox').last().check();await button('保存授权').click();
 await row('新名称').getByText('← 双向 →').waitFor();
 await button('管理',row('新名称')).click();
 for(const box of await modal.getByRole('checkbox').all())await box.uncheck();
 await button('保存授权').click();await row('新名称').waitFor({state:'detached'});
 console.log('PASS rename kept short address, directed, mutual and revoke');
 await button('通讯录').click();
 await p.locator('#query').fill(address);
 assert.equal(await p.locator('.row:not(.heading)').count(),1);
 await button('详情',row('新名称')).click();await button('暂停通信').click();
 await button('确认暂停通信').click();await row('新名称').getByText('已暂停').waitFor();
 await button('详情',row('新名称')).click();await button('恢复通信').click();await button('确认恢复通信').click();
 await row('新名称').getByText('已登记').waitFor();
 await button('详情',row('新名称')).click();await button('注销').click();
 assert(await button('确认注销会话').isDisabled());await modal.getByRole('textbox').fill(address);await button('确认注销会话').click();
 await row('新名称').waitFor({state:'detached'});await p.locator('#status').selectOption('retired');await row('新名称').waitFor();
 await p.reload();await row('架构设计').waitFor();
 await p.setViewportSize({width:390,height:820});await shot('mobile');
 assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
 assert.deepEqual(errors,[]);
 console.log('PASS address search, pause/restore, retirement confirmation, refresh, mobile width and zero JS errors');
} catch(e){if(p&&out)await p.screenshot({path:path.join(out,'fault.png')}).catch(()=>{});throw e;}
finally{if(browser)await browser.close();server.stdin.end('\n');}
}
main().catch(e=>{console.error(e.stack);process.exitCode=1});


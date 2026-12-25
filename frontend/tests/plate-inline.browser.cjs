const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.setDefaultTimeout(5000);
    const names = ['左上','右上','右下','左下'];
    const boxes = ['浙A12345','浙B12345'].map((number,i) => ({
      x:50, y:50+i*120, width:120, height:50, label:'plate', description:'',
      plate_review:{ reason:'low_confidence', candidates:[number] },
      keypoints:names.map((name,k)=>({name,x:50+(k===1||k===2?120:0),y:50+i*120+(k>1?50:0),visibility:2}))
    }));
    let ann = { id:'ann', asset_id:'image', version:1, is_latest:true, review_status:'pending',
      annotation_source:'auto', annotation_data:{ boxes, negative:false } };
    await page.addInitScript(() => localStorage.setItem('token','synthetic-ui-only'));
    await page.route('**/*', route => {
      const {origin,pathname:p} = new URL(route.request().url());
      if (origin !== 'http://127.0.0.1:3184') return route.abort();
      if (!p.startsWith('/api/')) return route.fulfill({
        path:path.join(__dirname,'../dist',p==='/annotate/image'?'index.html':p)
      });
      const json = data => route.fulfill({json:data});
      if (p==='/api/auth/me') return json({id:1,username:'test',role:'user'});
      if (p==='/api/assets/image') return json({id:'image',project_id:'project',original_name:'example.png',width:640,height:360});
      if (p==='/api/projects/project') return json({id:'project',project_name:'测试',task_type:'detection',label_schema:{labels:['plate'],keypoints:names}});
      if (p==='/api/assets/image/content') return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"/>'});
      if (p==='/api/assets/image/neighbors') return json({matched:true,position:1,total:1});
      if (p==='/api/annotations') return json({items:[ann],total:1});
      if (p==='/api/annotations/ann' && route.request().method()==='PUT') {
        ann = {...ann,...route.request().postDataJSON(),version:2};
        return json(ann);
      }
      return json([]);
    });
    await page.goto('http://127.0.0.1:3184/annotate/image');
    const first = page.getByRole('textbox',{name:'第1框车牌号码'});
    const second = page.getByRole('textbox',{name:'第2框车牌号码'});
    assert.equal(await second.inputValue(),'浙B12345');
    await second.fill('浙R98765');
    await second.press('Enter');
    assert.equal(await first.inputValue(),'浙A12345');
    await page.locator('svg text').filter({hasText:'浙R98765'}).waitFor();
    const save = page.waitForRequest(r=>r.method()==='PUT' && r.url().endsWith('/annotations/ann'));
    await page.getByRole('button',{name:'保存标注',exact:true}).click();
    const saved = (await save).postDataJSON().annotation_data.boxes;
    assert.deepEqual(saved.map(b=>b.description),['浙A12345','浙R98765']);
    assert.deepEqual(saved.map(b=>b.keypoints),boxes.map(b=>b.keypoints));
    assert.deepEqual(saved[0].plate_review,boxes[0].plate_review);
    assert(!saved[1].plate_review);
  } finally {
    await browser.close();
  }
})();

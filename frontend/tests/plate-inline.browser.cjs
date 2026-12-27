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
      keypoints:names.map((name,k)=>({name,x:50+(k===1||k===2?120:0),y:50+i*120+(k>1?50:0)+(k===1?8:0),visibility:2}))
    }));
    let ann = { id:'ann', asset_id:'image', version:1, is_latest:true, review_status:'pending',
      annotation_source:'auto', annotation_data:{ boxes, negative:false } };
    const reviews = [];
    let failSave = false;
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
      if (p==='/api/annotations/assets/image/events') return json([
        {id:'review',user_id:2,username:'reviewer',action:'approve',detail:{version:2},created_at:'2026-12-25T00:02:00Z'},
        {id:'edit',user_id:1,username:'editor',action:'update',detail:{version:2},created_at:'2026-12-25T00:01:00Z'},
        {id:'model',user_id:0,action:'create',detail:{version:1,source:'auto'},created_at:'2026-12-25T00:00:00Z'}
      ]);
      if (p==='/api/annotations') return json({items:[ann],total:1});
      if (p==='/api/annotations/ann' && route.request().method()==='PUT') {
        if (failSave) return route.fulfill({status:409,json:{detail:'版本冲突'}});
        ann = {...ann,...route.request().postDataJSON(),version:2,id:'ann2'};
        return json(ann);
      }
      if (p.endsWith('/review')) {
        reviews.push([p,route.request().postDataJSON()]);
        ann = {...ann,review_status:'rejected'};
        return json(ann);
      }
      return json([]);
    });
    await page.goto('http://127.0.0.1:3184/annotate/image');
    const first = page.getByRole('textbox',{name:'第1框车牌号码'});
    const second = page.getByRole('textbox',{name:'第2框车牌号码'});
    assert.equal(await second.inputValue(),'浙B12345');
    await page.locator('svg polygon[points="50,50 170,58 170,100 50,100"]').first().waitFor();
    await page.locator('p').filter({hasText:'审核通过 · reviewer（ID 2） · v2'}).waitFor();
    await page.locator('p').filter({hasText:'修改标注 · editor（ID 1） · v2'}).waitFor();
    await page.locator('p').filter({hasText:'自动创建标注 · 用户0 · v1'}).waitFor();
    await second.fill('浙');
    await second.press('x');
    assert.equal(await second.inputValue(),'浙x');
    await second.fill('浙R98765');
    await second.press('Enter');
    assert.equal(await first.inputValue(),'浙A12345');
    await page.locator('svg text').filter({hasText:'浙R98765'}).waitFor();
    const save = page.waitForRequest(r=>r.method()==='PUT' && r.url().endsWith('/annotations/ann'));
    await page.keyboard.press('x');
    const saved = (await save).postDataJSON().annotation_data.boxes;
    assert.deepEqual(saved.map(b=>b.description),['浙A12345','浙R98765']);
    assert.deepEqual(saved.map(b=>b.keypoints),boxes.map(b=>b.keypoints));
    assert.deepEqual(saved[0].plate_review,boxes[0].plate_review);
    assert(!saved[1].plate_review);
    await page.getByText('v2 · 已驳回',{exact:true}).first().waitFor();
    assert.equal(reviews.length,1);
    assert.equal(reviews[0][0],'/api/annotations/ann2/review');
    assert.equal(reviews[0][1].approved,false);
    assert.equal(reviews[0][1].review_comment,undefined);
    ann = {...ann, review_status:'pending'};
    await page.reload();
    await page.getByRole('button',{name:'驳回（X）',exact:true}).click();
    await page.getByText('v2 · 已驳回',{exact:true}).first().waitFor();
    assert.equal(reviews.length,2);
    ann = {...ann, id:'ann', review_status:'pending'};
    await page.reload();
    await first.focus();
    const handle = page.locator('circle[data-keypoint="左上"]');
    await handle.waitFor();
    const pos = await handle.boundingBox();
    const x = pos.x+pos.width/2, y = pos.y+pos.height/2;
    await page.mouse.move(x,y);
    await page.mouse.down();
    await page.mouse.move(x-12,y-12);
    await page.mouse.up();
    failSave = true;
    const failed = page.waitForRequest(r=>r.method()==='PUT');
    await page.getByRole('button',{name:'保存并驳回（X）'}).click();
    const moved = (await failed).postDataJSON().annotation_data.boxes[0];
    assert(moved.x < 50 && moved.y < 50);
    assert.equal(moved.x,moved.keypoints[0].x);
    assert.equal(moved.y,moved.keypoints[0].y);
    assert.equal(moved.x+moved.width,170);
    assert.equal(moved.y+moved.height,100);
    await page.getByText(/保存或审核失败/).first().waitFor();
    assert.equal(reviews.length,2);
  } finally {
    await browser.close();
  }
})();

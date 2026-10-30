import assert from "node:assert/strict";
import { chromium } from "playwright";

const browser=await chromium.launch({headless:true,executablePath:process.env.MAC_BROWSER_EXECUTABLE||undefined});
try {
  const page=await browser.newPage({viewport:{width:320,height:740},locale:"it-IT"});
  let viewer=false;let inventoryCalls=0;let fail=false;
  const errors=[];page.on("pageerror",e=>errors.push(String(e)));
  const snapshot={schema_version:1,collected_at:new Date().toISOString(),total_bytes:40000000000,free_bytes:2000000000,
    free_change_bytes:1000000000,stale:false,projects:[{name:"project-a",bytes:1000000000,dependency_bytes:500000000,
    activity:"needs_review",last_commit:"2026-08-01"}],jobs:[{label:"Archivio",state:"error",collected_at:null,
    eligible_bytes:1000,removed_bytes:0,error_count:1,url:"https://example.invalid/archive"}]};
  const json=(route,body,status=200)=>route.fulfill({status,contentType:"application/json",body:JSON.stringify(body)});
  await page.route("**/api/v1/**",route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==="/api/v1/auth/session")return json(route,{username:"admin",role:viewer?"viewer":"admin",csrf_token:"test-csrf"});
    if(path==="/api/v1/config")return json(route,{allowed_roots:["/workspace"],workspace_presets:{}});
    if(path==="/api/v1/sessions")return json(route,{sessions:[]});
    if(path==="/api/v1/agent-statuses")return json(route,{statuses:[]});
    if(path==="/api/v1/storage-inventory"){inventoryCalls++;return json(route,fail?{detail:"unavailable"}:snapshot,fail?503:200);}
    if(["/api/v1/disk-space","/api/v1/cpu-load","/api/v1/provider-rate-limits","/api/v1/orchestrator-state"].includes(path))return json(route,null);
    return json(route,{detail:"not found"},404);
  });
  const base=process.env.MAC_BROWSER_BASE_URL||"http://127.0.0.1:4177";
  await page.goto(base);await page.getByRole("button",{name:/Altre azioni|More actions/}).click();
  await page.getByRole("menuitem",{name:"Spazio e archiviazione"}).click();
  await page.getByRole("heading",{name:"Spazio e archiviazione",exact:true}).waitFor();
  await page.getByRole("heading",{name:"project-a",exact:true}).waitFor();
  assert.equal(inventoryCalls,1);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  fail=true;await page.getByRole("button",{name:"Rileggi inventario"}).click();
  await page.getByText(/Inventario non raggiungibile/).waitFor();
  assert.equal(await page.getByRole("heading",{name:"project-a",exact:true}).count(),1);
  await page.getByRole("button",{name:"Torna alle sessioni"}).click();
  viewer=true;await page.reload();await page.getByRole("button",{name:/Altre azioni|More actions/}).click();
  assert.equal(await page.getByRole("menuitem",{name:"Spazio e archiviazione"}).count(),0);
  assert.deepEqual(errors,[]);console.log("Spazio: navigazione, mobile 320px, refresh fallito con dati conservati e ruolo viewer verificati");
} finally {await browser.close();}

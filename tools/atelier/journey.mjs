// THE CLIENT'S WHOLE JOURNEY, end to end: read, save, reopen, export both formats, and try to open
// somebody else's report. Run it with the dev kit up:
//   node tools/atelier/journey.mjs client AtelierClient2026
// A second argument pair runs it as anybody else. OTHER_SLUG, if set, names a report belonging to
// someone else that must come back refused. roles.mjs covers who may do what; this one covers whether
// the thing works at all for the audience it was built for.
const BASE="http://127.0.0.1:3002";
const jar={}; const put=r=>{for(const c of (r.headers.getSetCookie?.()||[])){const[k,v]=c.split(";")[0].split("=");jar[k]=v;}};
const ck=()=>Object.entries(jar).map(([k,v])=>k+"="+v).join("; ");
const U=process.argv[2], P=process.argv[3];
let r=await fetch(BASE+"/login/",{redirect:"manual"}); put(r);
const t=(await r.text()).match(/name="csrf_token"[^>]*value="([^"]+)"/);
r=await fetch(BASE+"/login/",{method:"POST",redirect:"manual",headers:{"content-type":"application/x-www-form-urlencoded",cookie:ck()},body:new URLSearchParams({csrf_token:t[1],username:U,password:P}).toString()}); put(r);
// the token the page itself carries — Superset's /api/v1/security/csrf_token/ is 403 for a bare role
const page=await (await fetch(BASE+"/sharpsight/atelier/",{headers:{cookie:ck()}})).text();
const csrf=(page.match(/id="csrf_token"[^>]*value="([^"]+)"/)||[])[1];
const H=()=>({cookie:ck(),"content-type":"application/json","X-CSRFToken":csrf,Referer:BASE+"/sharpsight/atelier/"});
const ok=(n,c,x="")=>console.log((c?"PASS":"FAIL").padEnd(5)+n+(x?"  "+x:""));

ok("page carries a CSRF token", !!csrf);
const views=(await (await fetch(BASE+"/sharpsight/atelier/api/views",{headers:{cookie:ck()}})).json()).views;
ok("sees only published views", views.length>0, views.map(v=>v.label).join(", "));
ok("no hidden column reaches the client", !views.some(v=>v.columns.some(c=>c.hidden)));

const V=views.find(v=>v.id==="rapports.v_qualite_region_jour");
const state={view:V.id,columns:[{name:"region"},{name:"active_users",agg:"sum"}],filters:[],sort:null,limit:100,totals:true};
let x=await fetch(BASE+"/sharpsight/atelier/api/run",{method:"POST",headers:H(),body:JSON.stringify(state)});
let j=await x.json();
ok("run", x.status===200 && j.rows.length===16, j.rows.length+" rows, total "+(j.totals||[]).join("/"));
ok("no SQL in a client's answer", j.sql===null && j.params===null);

x=await fetch(BASE+"/sharpsight/atelier/api/reports",{method:"POST",headers:H(),body:JSON.stringify({name:"Rapport du client",state})});
j=await x.json(); const slug=j.slug;
ok("save", x.status===200 && !!slug, slug||JSON.stringify(j).slice(0,80));

j=await (await fetch(BASE+"/sharpsight/atelier/api/reports/"+slug,{headers:{cookie:ck()}})).json();
ok("reopen", j.name==="Rapport du client" && j.state.columns.length===2);

const mine=(await (await fetch(BASE+"/sharpsight/atelier/api/reports",{headers:{cookie:ck()}})).json()).reports;
ok("Rapports lists it", mine.some(x=>x.slug===slug), mine.length+" report(s)");
const all=(await (await fetch(BASE+"/sharpsight/atelier/api/reports?scope=all",{headers:{cookie:ck()}})).json()).reports;
ok("scope=all gives a client no more than their own", all.length===mine.length, all.length+" vs "+mine.length);
const other=process.env.OTHER_SLUG;
if (other){ const o=await fetch(BASE+"/sharpsight/atelier/api/reports/"+other,{headers:{cookie:ck()}});
  ok("somebody else's report is refused", o.status===404||o.status===403, "HTTP "+o.status); }

for (const fmt of ["xlsx","csv"]){
  const f=await fetch(BASE+"/sharpsight/atelier/api/export",{method:"POST",
    headers:{cookie:ck(),"content-type":"application/x-www-form-urlencoded",Referer:BASE+"/sharpsight/atelier/"},
    body:new URLSearchParams({csrf_token:csrf,format:fmt,state:JSON.stringify(state)}).toString()});
  const buf=Buffer.from(await f.arrayBuffer());
  ok("export "+fmt, f.status===200 && buf.length>400 && !f.headers.get("content-type").includes("json"),
     buf.length+" bytes, "+f.headers.get("content-type"));
}
await fetch(BASE+"/sharpsight/atelier/api/reports/"+slug,{method:"DELETE",headers:H()});
console.log("cleaned up", slug);

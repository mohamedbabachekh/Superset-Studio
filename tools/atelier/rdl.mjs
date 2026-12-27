// AN SSRS REPORT COMES OVER WHOLE, OR SAYS WHAT IT LOST.
//
// A small RDL whose queries run on the dev kit's own PostgreSQL, so every step is real: the import, each
// table's run, the cross-table's shape, the YAML round trip, and who may open the result.
//
//   DEVKIT_ADMIN_USER=admin DEVKIT_ADMIN_PASSWORD=… node tools/atelier/rdl.mjs
const BASE = "http://127.0.0.1:3002", ROOT = BASE + "/sharpsight/atelier";
let failed = 0;
const ok = (what, cond, extra = "") => { if (!cond) failed++; console.log(`  ${cond ? "PASS" : "FAIL"} ${what}${extra ? "  — " + extra : ""}`); };
async function signIn(user, pass) {
  const jar = {}, keep = r => (r.headers.getSetCookie?.() || []).forEach(c => { const [k, v] = c.split(";")[0].split("="); jar[k] = v; });
  const ck = () => Object.entries(jar).map(([k, v]) => k + "=" + v).join("; ");
  let r = await fetch(BASE + "/login/"); keep(r);
  const token = /name="csrf_token"[^>]*value="([^"]+)"/.exec(await r.text())[1];
  r = await fetch(BASE + "/login/", { method: "POST", redirect: "manual", headers: { cookie: ck(), "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ csrf_token: token, username: user, password: pass }) }); keep(r);
  if (r.status !== 302) throw new Error(user + ": sign-in refused");
  const csrf = /id="csrf_token"[^>]*value="([^"]+)"/.exec(await (await fetch(ROOT + "/", { headers: { cookie: ck() } })).text())[1];
  const call = async (method, p, body) => { const r = await fetch(ROOT + p, { method, headers: { cookie: ck(), "content-type": "application/json", "X-CSRFToken": csrf, Referer: ROOT + "/" }, body: body && JSON.stringify(body) });
    const t = await r.text(); let j = null; try { j = JSON.parse(t); } catch {} return { status: r.status, j, t }; };
  return { get: p => call("GET", p), post: (p, b) => call("POST", p, b), del: p => call("DELETE", p) };
}
const [A, N, C] = await Promise.all([signIn(process.env.DEVKIT_ADMIN_USER || "admin", process.env.DEVKIT_ADMIN_PASSWORD || ""),
  signIn("analyste", "Analyste2026"), signIn("client", "AtelierClient2026")]);

const tb = (v, top = "") => `<Textbox Name="t${Math.random().toString(36).slice(2)}"><Paragraphs><Paragraph><TextRuns><TextRun><Value>${v}</Value></TextRun></TextRuns></Paragraph></Paragraphs>${top && `<Top>${top}cm</Top>`}</Textbox>`;
const cell = v => `<TablixCell><CellContents>${tb(v)}</CellContents></TablixCell>`;
const row = a => `<TablixRow><TablixCells>${a.map(cell).join("")}</TablixCells></TablixRow>`;
const field = (n, t) => `<Field Name="${n}"><DataField>${n}</DataField><rd:TypeName>System.${t}</rd:TypeName></Field>`;
const ds = (n, src, sql, fields, extra = "") => `<DataSet Name="${n}"><Query><DataSourceName>${src}</DataSourceName>${extra}<CommandText>${sql}</CommandText></Query><Fields>${fields}</Fields></DataSet>`;
const Q1 = "select region, qoe_score, 'à 12 :00' as heure\nfrom rapports.v_qualite_region_jour -- la source\nwhere date = '2026-07-27' order by region; \n\n-- ancien filtre";
const one = `<TablixBody><TablixRows>${row(["=Fields!x.Value"])}</TablixRows></TablixBody><TablixRowHierarchy><TablixMembers><TablixMember><Group Name="Details"/></TablixMember></TablixMembers></TablixRowHierarchy>`;
const rdl = `<?xml version="1.0" encoding="utf-8"?><Report xmlns="http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition" xmlns:rd="http://schemas.microsoft.com/SQLServer/reporting/reportdesigner">
<DataSources><DataSource Name="a"><DataSourceReference>/TEST_PG</DataSourceReference></DataSource><DataSource Name="b"><DataSourceReference>/TEST_NULLE</DataSourceReference></DataSource></DataSources>
<DataSets>${ds("D1", "a", Q1, field("region", "String") + field("qoe_score", "Double") + field("heure", "String"))}
${ds("D2", "a", "select region, date, qoe_score from rapports.v_qualite_region_jour where date between '2026-07-27' and '2026-07-30'", field("region", "String") + field("date", "DateTime") + field("qoe_score", "Double"))}
${ds("D3", "b", "select 1 as x", field("x", "Int32"))}
${ds("D4", "a", "delete from t", field("x", "Int32"))}</DataSets>
<ReportSections><ReportSection><Body><ReportItems>${tb("Qualité par région", "0")}
<Tablix Name="T1"><TablixBody><TablixRows>${row(["Région", "Score", "Écart"])}${row(["=Fields!region.Value", "=Fields!qoe_score.Value", "=Code.Ecart(Fields!qoe_score.Value)"])}</TablixRows></TablixBody>
<TablixRowHierarchy><TablixMembers><TablixMember/><TablixMember><Group Name="Details"/></TablixMember></TablixMembers></TablixRowHierarchy><DataSetName>D1</DataSetName><Top>1cm</Top></Tablix>
${tb("Score par jour", "5")}<Tablix Name="T2"><TablixBody><TablixRows>${row(["=Sum(Fields!qoe_score.Value)"])}</TablixRows></TablixBody>
<TablixColumnHierarchy><TablixMembers><TablixMember><Group Name="J"><GroupExpressions><GroupExpression>=Fields!date.Value</GroupExpression></GroupExpressions></Group><TablixHeader><CellContents>${tb("=Fields!date.Value")}</CellContents></TablixHeader></TablixMember></TablixMembers></TablixColumnHierarchy>
<TablixRowHierarchy><TablixMembers><TablixMember><Group Name="R"><GroupExpressions><GroupExpression>=Fields!region.Value</GroupExpression></GroupExpressions></Group><TablixHeader><CellContents>${tb("=Fields!region.Value")}</CellContents></TablixHeader></TablixMember></TablixMembers></TablixRowHierarchy><DataSetName>D2</DataSetName><Top>6cm</Top></Tablix>
<Tablix Name="T3">${one}<DataSetName>D3</DataSetName><Top>9cm</Top></Tablix><Tablix Name="T4">${one}<DataSetName>D4</DataSetName><Top>10cm</Top></Tablix>
</ReportItems></Body></ReportSection></ReportSections></Report>`;
const pub = (await A.get("/api/published")).j;
const db = (pub.views || pub.published).find(v => (v.view_id || v.id) === "rapports.v_qualite_region_jour").database_id;
const send = (who, xml = rdl) => who.post("/api/rdl/import", { files: [{ path: "Contrôle/Dossier/Rapport témoin RDL.rdl", xml }], sources: { TEST_PG: db } });

console.log("\n— the file becomes a report —");
let r = await send(N); ok("an analyst may not import RDL files", r.status === 403);
r = await send(A); const f = r.j?.files?.[0] || {}; const slug = f.slug;
ok("the import answers with its state", f.status === "warn" && !!slug, JSON.stringify(f));
r = await send(A); ok("the same file again changes nothing", r.j.files[0].unchanged === true);
r = await A.get("/api/reports/" + slug); const rep = r.j, B = rep.state.blocks;
ok("four tables, titled from the page", B.length === 4 && B[0].title === "Qualité par région" && B[1].title === "Score par jour", B.map(b => b.title).join(" | "));
ok("headings come across", B[0].columns.map(c => c.label).join() === "Région,Score");
ok("the lost computed column is named", B[0].notes.some(n => n.includes("Écart")));
ok("a source tied to nothing is said, with its SQL kept", /TEST_NULLE/.test(B[2].problem) && B[2].sql === "select 1 as x", B[2].problem);
ok("a query that writes is refused", !!B[3].problem && !B[3].view, B[3].problem);
ok("the report is filed where the file was", rep.folder === "Contrôle/Dossier" && rep.shared === false);

console.log("\n— it runs —");
const run = b => A.post("/api/run", { view: b.view, columns: b.columns, filters: b.filters, sort: b.sort, limit: b.limit });
r = await run(B[0]); ok("the first table returns rows, in the query's own order", r.status === 200 && r.j.rows.length > 3 && r.j.rows.every((x, i, a) => !i || a[i - 1][0] <= x[0]), r.j.error || r.j.rows.length + " rows, " + r.j.ms + " ms");
ok("nothing regroups the author's rows", !/group by/i.test(r.j.sql.split("ss_src")[1] || ""));
r = await run(B[1]); ok("the cross-table returns one line per region and day", r.status === 200 && B[1].pivot.cols[0] === "date" && B[1].pivot.rows[0] === "region" && r.j.grouped, r.j.error || r.j.rows.length + " rows");

console.log("\n— nobody gains anything —");
ok("the queries stay out of the catalogue", !(await A.get("/api/views")).t.includes("rdl.q_"));
ok("a client cannot open it", (await C.get("/api/reports/" + slug)).status === 404);
ok("a client cannot run its view", (await C.post("/api/run", { view: B[0].view, columns: B[0].columns })).status === 400);
await A.post("/api/reports/" + slug + "/shared", { shared: true });
ok("shared, it is still closed to a client: its data is the team's", (await C.get("/api/reports/" + slug)).status === 404 && !(await C.get("/api/reports?light=1")).t.includes(slug));
r = await N.get("/api/reports/" + slug); ok("shared, the team opens it", r.status === 200 && r.j.state.blocks.length === 4);
r = await A.post("/api/reports", { slug, name: "x", state: { view: "rapports.v_qualite_region_jour", columns: [{ name: "region" }] } });
ok("the one-table builder cannot overwrite it", r.status === 409);

console.log("\n— it leaves and returns as YAML —");
const y = (await A.get("/api/reports/" + slug + "/bundle")).t;
ok("the file holds every table and the SQL", /^bundle: 2$/m.test(y) && (y.match(/title:/g) || []).length === 4 && y.includes("-- la source"));
const edited = y.replace("title: Score par jour", "title: Score quotidien");
r = await A.post("/api/reports/import", { yaml: edited, replace: true });
ok("an edited file is taken back", r.j?.imported?.length === 1, JSON.stringify(r.j?.refused || r.j));
const after = (await A.get("/api/reports/" + slug)).j;
ok("the edit is there and the rest is unchanged", after.state.blocks[1].title === "Score quotidien" && JSON.stringify(after.state.blocks[1].pivot) === JSON.stringify(B[1].pivot) && after.state.blocks[0].columns[0].label === "Région" && after.folder === rep.folder && after.shared === true);
r = await A.post("/api/reports/import", { yaml: y.replace(/- name: qoe_score/, "- name: qoe_scor"), replace: true, dry_run: true });
ok("a typo is refused with the table named", r.j.reports.length === 0 && /Qualité par région/.test(r.j.refused[0].why), r.j.refused?.[0]?.why);

console.log("\n— a file that is not a report —");
r = await send(A, "<!DOCTYPE x [<!ENTITY a 'b'>]><Report/>"); ok("a document type declaration is refused", r.j.files[0].status === "refused");
r = await send(A, "<Report"); ok("broken XML is refused", r.j.files[0].status === "refused", r.j.files[0].why);
if (!process.argv.includes("--keep")) ok("the test report is removed", (await A.del("/api/reports/" + slug)).status === 200); else console.log("KEPT", slug);
console.log(failed ? `\n${failed} FAILED` : "\nALL PASS"); process.exit(failed ? 1 : 0);

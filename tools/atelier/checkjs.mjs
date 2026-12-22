/*  Pull the <script> out of a Jinja template and check it parses.
 *
 *  A template is not JavaScript, so nothing type-checks it on the way in: a stray quote ships, and the
 *  page is blank with one line in the console nobody is watching. We shipped exactly that once (a string
 *  opened with ' and closed with "). This is the cheapest guard there is.
 *
 *  node tools/atelier/checkjs.mjs <template.html> [...]
 */
import { readFileSync } from "node:fs";

let bad = 0;
for (const file of process.argv.slice(2)) {
  const html = readFileSync(file, "utf8");
  const blocks = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
  if (!blocks.length) { console.log(`${file}: no script`); continue; }
  blocks.forEach((js, i) => {
    try {
      new Function(js);                       // parses without running a line of it
      console.log(`${file} [script ${i + 1}]: parses OK (${js.length} chars)`);
    } catch (e) {
      bad++;
      console.log(`${file} [script ${i + 1}]: ${e.message}`);
    }
  });
}
process.exit(bad ? 1 : 0);

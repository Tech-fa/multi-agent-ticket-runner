#!/usr/bin/env node
// Check that the NestJS controllers and DTOs a branch changes are fully documented for Swagger.
// Run it from the backend folder (the one with package.json and node_modules/typescript).
//
//   node check-swagger-docs.cjs            files changed against SWAGGER_CHECK_BASE (default origin/main)
//   node check-swagger-docs.cjs --all      every controller and DTO under src/ (a full report)
//   node check-swagger-docs.cjs FILE...    only these files
//
// Controller rules, per class: @ApiTags and @ApiBearerAuth (unless the class is public).
// Per route handler (@Get, @Post, @Put, @Patch, @Delete):
//   - @ApiOperation with a summary of at least 3 words.
//   - A typed success response: @ApiOkResponse / @ApiCreatedResponse / @ApiResponse with `type` or `schema`,
//     or @ApiNoContentResponse.
//   - @ApiUnauthorizedResponse, unless the route or class is public (@Public, @SkipAuth, @AllowAnonymous).
//   - Takes a @Body or @Query: @ApiBadRequestResponse. @Post/@Put/@Patch: a @Body typed with a class or @ApiBody.
//   - Each :param in the path: a @Param DTO or @ApiParam with a description.
//   - @Query: a typed query DTO or @ApiQuery with a description for each query.
// DTO rules, per exported class in a DTO file: every property has @ApiProperty, @ApiPropertyOptional or
// @ApiHideProperty, and the first two carry a description.
"use strict";
const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");
const { createRequire } = require("module");

let ts;
try {
  ts = createRequire(path.join(process.cwd(), "package.json"))("typescript");
} catch {
  console.error("check-swagger-docs: run this from the backend folder; typescript was not found in its node_modules.");
  process.exit(2);
}

const HTTP = new Set(["Get", "Post", "Put", "Patch", "Delete"]);
const WRITE = new Set(["Post", "Put", "Patch"]);
const PUBLIC = new Set(["Public", "SkipAuth", "AllowAnonymous", "IsPublic"]);
const SUCCESS_TYPED = new Set(["ApiOkResponse", "ApiCreatedResponse", "ApiResponse", "ApiAcceptedResponse"]);
const isController = (f) => /\.controller\.ts$/.test(f) && !/\.spec\.ts$/.test(f);
const isDto = (f) => (/(^|\/)(dtos?|[^/]*\.dtos?)\.ts$/.test(f) || /\/dtos?\/[^/]+\.ts$/.test(f)) && !/\.spec\.ts$/.test(f);

function changedFiles() {
  const base = process.env.SWAGGER_CHECK_BASE || "origin/main";
  let out = "";
  try {
    out = execFileSync("git", ["diff", "--name-only", "--diff-filter=AM", `${base}...HEAD`, "--", "src"], { encoding: "utf8" });
  } catch {
    console.error(`check-swagger-docs: cannot diff against ${base}.`);
    process.exit(2);
  }
  const prefix = execFileSync("git", ["rev-parse", "--show-prefix"], { encoding: "utf8" }).trim();
  return out.split("\n").filter(Boolean).map((f) => (prefix && f.startsWith(prefix) ? f.slice(prefix.length) : f));
}

function allFiles(dir = "src", acc = []) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) {
      if (e.name !== "node_modules" && e.name !== "migrations") allFiles(p, acc);
    } else acc.push(p);
  }
  return acc;
}

const decorators = (node) => (ts.canHaveDecorators && ts.canHaveDecorators(node) ? ts.getDecorators(node) || [] : node.decorators || []);
function decoName(d) {
  const e = d.expression;
  if (ts.isCallExpression(e)) return e.expression.getText();
  return e.getText();
}
function decoArg(d) {
  const e = d.expression;
  return ts.isCallExpression(e) && e.arguments.length ? e.arguments[0] : null;
}
function objProp(obj, name) {
  if (!obj || !ts.isObjectLiteralExpression(obj)) return null;
  for (const p of obj.properties) {
    if (p.name && p.name.getText().replace(/["']/g, "") === name) return p;
  }
  return null;
}
function strValue(prop) {
  if (!prop || !ts.isPropertyAssignment(prop)) return null;
  const v = prop.initializer;
  if (ts.isStringLiteral(v) || ts.isNoSubstitutionTemplateLiteral(v)) return v.text;
  return v.getText(); // a constant or template: treat as present
}

function checkController(file, sf, problems) {
  const visit = (node) => {
    if (ts.isClassDeclaration(node) && decorators(node).some((d) => decoName(d) === "Controller")) {
      const cls = decorators(node).map(decoName);
      const clsPublic = cls.some((n) => PUBLIC.has(n));
      const name = node.name ? node.name.text : "controller";
      if (!cls.includes("ApiTags")) problems.push(`${file}: ${name} has no @ApiTags.`);
      if (!clsPublic && !cls.includes("ApiBearerAuth")) problems.push(`${file}: ${name} has no @ApiBearerAuth.`);
      for (const m of node.members) {
        if (!ts.isMethodDeclaration(m)) continue;
        const ds = decorators(m);
        const names = ds.map(decoName);
        const http = names.find((n) => HTTP.has(n));
        if (!http) continue;
        const httpDeco = ds.find((d) => decoName(d) === http);
        const routeArg = decoArg(httpDeco);
        const route = routeArg && ts.isStringLiteral(routeArg) ? routeArg.text : "";
        const where = `${file}: ${http.toUpperCase()} ${route || "/"} (${m.name.getText()})`;
        const isPublic = clsPublic || names.some((n) => PUBLIC.has(n));

        const op = ds.find((d) => decoName(d) === "ApiOperation");
        const summary = op ? strValue(objProp(decoArg(op), "summary")) : null;
        if (!summary) problems.push(`${where}: no @ApiOperation summary.`);
        else if (summary.trim().split(/\s+/).length < 3) problems.push(`${where}: the @ApiOperation summary "${summary}" is too short; say what it does.`);

        const typed = ds.some((d) => {
          const n = decoName(d);
          if (n === "ApiNoContentResponse") return true;
          if (!SUCCESS_TYPED.has(n)) return false;
          const a = decoArg(d);
          if (n === "ApiResponse") {
            const status = a ? strValue(objProp(a, "status")) : null;
            if (status && !/^2/.test(String(status))) return false;
          }
          return !!(objProp(a, "type") || objProp(a, "schema"));
        });
        if (!typed) problems.push(`${where}: no typed success response (@ApiOkResponse({ type: ... }) or similar).`);
        if (!isPublic && !names.includes("ApiUnauthorizedResponse")) problems.push(`${where}: no @ApiUnauthorizedResponse.`);
        const params = m.parameters.map((p) => ({ p, ds: decorators(p).map(decoName) }));
        const body = params.find((x) => x.ds.includes("Body"));
        const validates = params.some((x) => x.ds.includes("Body") || x.ds.includes("Query"));
        if (validates && !names.includes("ApiBadRequestResponse")) problems.push(`${where}: takes a body or query but has no @ApiBadRequestResponse.`);
        if (WRITE.has(http) && body && !names.includes("ApiBody")) {
          const t = body.p.type ? body.p.type.getText() : "";
          if (!t || /^(any|object|unknown|Record<.*>|\{.*\})$/s.test(t)) problems.push(`${where}: the @Body is untyped; use a DTO class or @ApiBody.`);
        }
        const pathParams = (route.match(/:([A-Za-z0-9_]+)/g) || []).map((s) => s.slice(1));
        const apiParams = ds.filter((d) => decoName(d) === "ApiParam");
        const paramDto = params.some((x) => x.ds.includes("Param") && !(decorators(x.p).find((d) => decoName(d) === "Param") || {}).expression?.arguments?.length && x.p.type && /^[A-Z]/.test(x.p.type.getText()));
        for (const pp of pathParams) {
          const documented = apiParams.some((d) => strValue(objProp(decoArg(d), "name")) === pp && strValue(objProp(decoArg(d), "description")));
          if (!documented && !paramDto) problems.push(`${where}: path parameter :${pp} has no @ApiParam description or @Param DTO.`);
        }
        for (const x of params.filter((x) => x.ds.includes("Query"))) {
          const qd = decorators(x.p).find((d) => decoName(d) === "Query");
          const key = qd && decoArg(qd) && ts.isStringLiteral(decoArg(qd)) ? decoArg(qd).text : null;
          if (key) {
            const ok = ds.some((d) => decoName(d) === "ApiQuery" && strValue(objProp(decoArg(d), "name")) === key && strValue(objProp(decoArg(d), "description")));
            if (!ok) problems.push(`${where}: query "${key}" has no @ApiQuery description.`);
          } else {
            const t = x.p.type ? x.p.type.getText() : "";
            if (!/^[A-Z]/.test(t) && !ds.some((d) => decoName(d) === "ApiQuery")) problems.push(`${where}: @Query is untyped; use a query DTO or @ApiQuery.`);
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(sf);
}

function checkDto(file, sf, problems) {
  for (const st of sf.statements) {
    if (!ts.isClassDeclaration(st) || !st.name) continue;
    if (!(st.modifiers || []).some((m) => m.kind === ts.SyntaxKind.ExportKeyword)) continue;
    for (const m of st.members) {
      if (!ts.isPropertyDeclaration(m)) continue;
      if ((m.modifiers || []).some((x) => x.kind === ts.SyntaxKind.StaticKeyword || x.kind === ts.SyntaxKind.PrivateKeyword)) continue;
      const ds = decorators(m);
      const names = ds.map(decoName);
      const where = `${file}: ${st.name.text}.${m.name.getText()}`;
      if (names.includes("ApiHideProperty")) continue;
      const api = ds.find((d) => ["ApiProperty", "ApiPropertyOptional"].includes(decoName(d)));
      if (!api) { problems.push(`${where} has no @ApiProperty.`); continue; }
      if (!strValue(objProp(decoArg(api), "description"))) problems.push(`${where}: @${decoName(api)} has no description.`);
    }
  }
}

const args = process.argv.slice(2);
let files;
if (args[0] === "--all") files = allFiles();
else if (args.length) files = args;
else files = changedFiles();
files = files.filter((f) => fs.existsSync(f) && (isController(f) || isDto(f)));

const problems = [];
for (const f of files) {
  const sf = ts.createSourceFile(f, fs.readFileSync(f, "utf8"), ts.ScriptTarget.Latest, true);
  if (isController(f)) checkController(f, sf, problems);
  else checkDto(f, sf, problems);
}
if (problems.length) {
  console.error(`Swagger documentation is incomplete in ${files.length} checked file(s): ${problems.length} problem(s).`);
  for (const p of problems.slice(0, 400)) console.error("- " + p);
  if (problems.length > 400) console.error(`...and ${problems.length - 400} more.`);
  console.error("Document every changed endpoint and DTO the way src/user/user.controller.ts and src/user/user.dto.ts do.");
  process.exit(1);
}
console.log(`Swagger documentation OK (${files.length} controller/DTO file(s) checked).`);

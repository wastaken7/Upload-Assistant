const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");
const assert = require("node:assert/strict");
const babel = require("../web_ui/static/js/node_modules/@babel/core");
const source = fs.readFileSync(
  require.resolve("../web_ui/static/js/debug_app.js"),
  "utf8",
);
const ast = babel.parseSync(source, { parserOpts: { plugins: ["jsx"] } });

// Evaluate only the argument-building declarations, not the React page.
function loadBuildPreviewArgs() {
  const wanted = new Set(["PREVIEW_ARGS", "quoteArg", "buildPreviewArgs"]);
  const code = ast.program.body
    .filter(
      (node) =>
        node.type === "VariableDeclaration" &&
        node.declarations.some((decl) => wanted.has(decl.id.name)),
    )
    .map((node) =>
      source.slice(node.start, node.end).replace(/^const /, "var "),
    )
    .join("\n");
  const context = vm.createContext({});
  vm.runInContext(code, context);
  return context.buildPreviewArgs;
}

const buildPreviewArgs = loadBuildPreviewArgs();
const PREVIEW =
  "--debug --screens 0 --skip-imagehost-upload --no-seed --nohash";

test("tracker field comes first, then extra arguments, then the preview's fixed flags", () => {
  assert.equal(
    buildPreviewArgs("aither, blu", "--tag X"),
    `--trackers AITHER,BLU --tag X ${PREVIEW}`,
  );
});

test("the preview's fixed flags win over the same flags in extra arguments", () => {
  const args = buildPreviewArgs("", "--screens 6");
  assert.equal(args, `--screens 6 ${PREVIEW}`);
  assert.ok(args.indexOf("--screens 6") < args.indexOf("--screens 0"));
});

test("a --trackers typed in extra arguments still overrides the tracker field", () => {
  const args = buildPreviewArgs("aither", "--trackers BLU");
  assert.ok(args.indexOf("--trackers AITHER") < args.indexOf("--trackers BLU"));
});

test("without trackers or extra arguments only the fixed flags are sent", () => {
  assert.equal(buildPreviewArgs("  ", "  "), PREVIEW);
});

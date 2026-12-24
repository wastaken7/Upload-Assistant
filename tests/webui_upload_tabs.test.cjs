const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const babel = require("../web_ui/static/js/node_modules/@babel/core");

const source = fs.readFileSync(
  path.join(__dirname, "../web_ui/static/js/app.js"),
  "utf8",
);
const ast = babel.parseSync(source, { parserOpts: { plugins: ["jsx"] } });
const declarations = new Map();
function walk(node) {
  if (!node || typeof node !== "object") return;
  if (node.type === "VariableDeclarator" && node.id.type === "Identifier")
    declarations.set(node.id.name, node.init);
  for (const [key, value] of Object.entries(node)) {
    if (["loc", "tokens", "comments"].includes(key)) continue;
    if (Array.isArray(value)) value.forEach(walk);
    else if (value && typeof value === "object") walk(value);
  }
}
walk(ast);
const plain = (value) => JSON.parse(JSON.stringify(value));

const fakeElement = () => ({
  children: [],
  textContent: "",
  style: {},
  appendChild(child) {
    this.children.push(child);
  },
  replaceChildren() {
    this.children = [];
  },
});

const STATE = {
  sessionId: "",
  isExecuting: false,
  isTerminalView: false,
  progressItems: [],
  selectedPath: "",
  selectedPaths: [],
  manualPathsText: null,
  customArgs: "",
  pathInputError: "",
  selectedArgumentPreset: "",
  userInput: "",
  uploadTabs: [],
  activeTabId: "",
  pendingCloseTabId: "",
  runGui: null,
};
const RunGui = (() => {
  const runGuiContext = { window: {} };
  vm.runInNewContext(
    fs.readFileSync(
      path.join(__dirname, "../web_ui/static/js/run_gui_state.js"),
      "utf8",
    ),
    runGuiContext,
  );
  return runGuiContext.window.UARunGui;
})();

function setup() {
  const context = vm.createContext({
    Set,
    Map,
    String,
    window: {},
    document: { createElement: fakeElement },
    setTimeout: () => {},
    screenshotMode: null,
    richOutputRef: { current: null },
    API_BASE: "/api",
    kills: [],
    apiFetch: async (url, options) => {
      context.kills.push([url, JSON.parse(options.body).session_id]);
      return { ok: true };
    },
    console,
    RunGui,
    isMobile: false,
    setActivePanel: () => {},
    resetRunGui: () => {},
    AbortController,
    TextDecoder,
    readSessionChunk: (reader) => reader.read(),
    hasDescFile: false,
    hasDescLink: false,
    schedulingEnabled: false,
  });
  for (const [name, initial] of Object.entries(STATE)) {
    context[name] = structuredClone(initial);
    const setter = `set${name[0].toUpperCase()}${name.slice(1)}`;
    context[setter] = (value) => {
      context[name] =
        typeof value === "function" ? value(context[name]) : value;
    };
  }
  for (const name of [
    "MAX_UPLOAD_TABS",
    "createUploadTabForm",
    "createUploadTabRuntime",
    "getUploadTabStatus",
    "sortProgressItems",
    "getTabRuntime",
    "refreshUploadTabStatus",
    "updateTabRun",
    "scrollTabOutput",
    "applyProgressEvent",
    "applyRunGuiEvent",
    "appendSystemMessage",
    "appendWelcomeMessage",
    "switchUploadTab",
    "createEmptyUploadTab",
    "addUploadTab",
    "closeUploadTab",
    "requestCloseUploadTab",
    "dismissTabSession",
    "UPLOAD_TAB_DRAFTS_KEY",
    "uploadTabFormHasContent",
    "loadUploadTabDrafts",
    "saveUploadTabDrafts",
    "setUploadTabTitle",
    "uploadTabFormHasSelection",
    "uploadPathKey",
    "uploadTabRanPath",
    "findUploadTabForPath",
    "openUploadTabForPath",
    "carryTabSelection",
    "replaceFinishedUploadTab",
    "replaceUploadTabInPlace",
    "canTakeTabForm",
    "carryTabArguments",
    "clearTerminal",
    "getDescriptionArgsError",
    "executeSinglePath",
    "readSessionStream",
    "followSession",
  ]) {
    const node = declarations.get(name);
    vm.runInContext(
      `var ${name} = ${source.slice(node.start, node.end)};`,
      context,
    );
  }
  context.uploadTabs = [{ id: "tab-1", number: 1, title: "", status: "idle" }];
  context.activeTabId = "tab-1";
  context.activeTabIdRef = { current: "tab-1" };
  context.uploadTabsRef = {
    get current() {
      return context.uploadTabs;
    },
  };
  context.uploadTabCounterRef = { current: 1 };
  context.tabRuntimeRef = {
    current: new Map([["tab-1", context.createUploadTabRuntime()]]),
  };
  return context;
}

const statusOf = (context, id) =>
  context.uploadTabs.find((tab) => tab.id === id).status;

test("background tab output, progress and run state never touch the visible tab", () => {
  const context = setup();
  context.updateTabRun("tab-1", { isExecuting: true, sessionId: "first" });
  context.customArgs = "--unattended";
  context.addUploadTab();

  assert.equal(context.activeTabIdRef.current, "tab-2");
  assert.equal(context.isExecuting, false);
  assert.equal(context.sessionId, "");
  assert.equal(context.customArgs, "");

  context.appendSystemMessage("background line", "info", "tab-1");
  context.applyProgressEvent(
    { id: "mkbrr-hash", status: "running", label: "Hashing" },
    "tab-1",
  );
  context.updateTabRun("tab-1", { isExecuting: false });

  const background = context.getTabRuntime("tab-1");
  assert.equal(
    background.output.children.at(-1).textContent,
    "background line",
  );
  assert.deepEqual(plain(context.progressItems), []);
  assert.equal(background.view.progressItems[0].id, "mkbrr-hash");
  assert.equal(context.isExecuting, false);
  assert.equal(statusOf(context, "tab-1"), "idle");

  context.switchUploadTab("tab-1");
  assert.equal(context.customArgs, "--unattended");
  assert.equal(context.progressItems[0].id, "mkbrr-hash");
  assert.equal(context.isExecuting, false);
});

test("GUI run events for a background tab stay in its runtime until shown", () => {
  const context = setup();
  context.updateTabRun("tab-1", { isExecuting: true, sessionId: "first" });
  context.addUploadTab();
  context.runGui = null;

  context.applyRunGuiEvent(
    {
      type: "gui",
      data: { kind: "tracker", tracker: "FAKE", status: "success", item: 1 },
    },
    "tab-1",
  );

  assert.equal(context.runGui, null);
  assert.equal(
    context.getTabRuntime("tab-1").gui.trackers["1:FAKE"].status,
    "success",
  );

  context.switchUploadTab("tab-1");
  assert.equal(context.runGui.trackers["1:FAKE"].status, "success");
});

test("tab status reports shared-resource waits and pending prompts", () => {
  const context = setup();
  context.updateTabRun("tab-1", { isExecuting: true });
  assert.equal(statusOf(context, "tab-1"), "running");

  context.applyProgressEvent({ id: "wait-torrent-hash", status: "waiting" });
  assert.equal(statusOf(context, "tab-1"), "waiting");

  const runtime = context.getTabRuntime("tab-1");
  runtime.awaiting = true;
  context.refreshUploadTabStatus("tab-1");
  assert.equal(statusOf(context, "tab-1"), "input");

  runtime.awaiting = false;
  context.applyProgressEvent({ id: "wait-torrent-hash", status: "completed" });
  assert.equal(statusOf(context, "tab-1"), "running");

  runtime.result = "error";
  context.updateTabRun("tab-1", { isExecuting: false });
  assert.equal(statusOf(context, "tab-1"), "error");
});

test("no more than the maximum number of tabs can be opened", () => {
  const context = setup();
  for (let i = 0; i < context.MAX_UPLOAD_TABS + 2; i++) context.addUploadTab();
  assert.equal(context.uploadTabs.length, context.MAX_UPLOAD_TABS);
});

test("closing a running tab asks first, then kills only its own session", async () => {
  const context = setup();
  context.updateTabRun("tab-1", { isExecuting: true, sessionId: "first" });
  context.addUploadTab();
  context.switchUploadTab("tab-1");
  let aborted = false;
  context.getTabRuntime("tab-1").controller = {
    abort: () => {
      aborted = true;
    },
  };

  context.requestCloseUploadTab("tab-1");
  assert.equal(context.pendingCloseTabId, "tab-1");
  assert.equal(context.uploadTabs.length, 2);

  await context.closeUploadTab("tab-1");
  assert.equal(aborted, true);
  assert.deepEqual(plain(context.kills), [["/api/kill", "first"]]);
  assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), ["tab-2"]);
  assert.equal(context.activeTabIdRef.current, "tab-2");
  assert.equal(context.getTabRuntime("tab-1"), undefined);

  // Late events from the killed run are dropped instead of resurrecting it.
  context.appendSystemMessage("late", "info", "tab-1");
  context.updateTabRun("tab-1", { isExecuting: false });
  assert.equal(context.getTabRuntime("tab-1"), undefined);
});

test("idle tabs close immediately; closing the last tab resets it", async () => {
  const context = setup();
  context.addUploadTab();
  context.requestCloseUploadTab("tab-2");
  assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), ["tab-1"]);
  assert.equal(context.activeTabIdRef.current, "tab-1");

  context.customArgs = "--anon";
  await context.closeUploadTab("tab-1");
  assert.equal(context.uploadTabs.length, 1);
  const [fresh] = context.uploadTabs;
  assert.notEqual(fresh.id, "tab-1");
  assert.equal(fresh.number, 1);
  assert.equal(context.activeTabIdRef.current, fresh.id);
  assert.equal(context.customArgs, "");
  assert.equal(context.getTabRuntime("tab-1"), undefined);
  assert.deepEqual(plain(context.kills), []);
});

test("resetting the only tab while it runs asks first, then kills it", async () => {
  const context = setup();
  context.updateTabRun("tab-1", { isExecuting: true, sessionId: "only" });
  context.requestCloseUploadTab("tab-1");
  assert.equal(context.pendingCloseTabId, "tab-1");

  await context.closeUploadTab("tab-1");
  assert.deepEqual(plain(context.kills), [["/api/kill", "only"]]);
  assert.equal(context.uploadTabs.length, 1);
  assert.equal(context.isExecuting, false);
  assert.equal(context.sessionId, "");
});

test("closing a finished tab forgets its server session", async () => {
  const context = setup();
  context.addUploadTab();
  const finished = context.getTabRuntime("tab-2");
  finished.sessionRecord = "finished-session";
  finished.result = "done";

  await context.closeUploadTab("tab-2");
  assert.deepEqual(plain(context.kills), [
    ["/api/session_dismiss", "finished-session"],
  ]);
});

test("server labels replace the tab title and keep the release name for the tooltip", () => {
  const context = setup();
  context.setUploadTabTitle(
    "tab-1",
    "Fictional Journey (2024)",
    "Fictional.Journey.2024.1080p",
  );
  context.setUploadTabTitle("tab-1", "", "ignored");
  assert.equal(context.uploadTabs[0].title, "Fictional Journey (2024)");
  assert.equal(context.uploadTabs[0].detail, "Fictional.Journey.2024.1080p");
});

test("prepared tab forms survive a reload through browser storage", () => {
  const context = setup();
  const stored = new Map();
  context.window.localStorage = {
    getItem: (key) => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, value),
    removeItem: (key) => stored.delete(key),
  };
  context.saveUploadTabDrafts([
    {
      form: {
        selectedPath: "/media/Fictional Journey 2024",
        customArgs: "--anon",
      },
    },
  ]);
  stored.set(
    context.UPLOAD_TAB_DRAFTS_KEY,
    JSON.stringify([
      ...JSON.parse(stored.get(context.UPLOAD_TAB_DRAFTS_KEY)),
      { form: { selectedPath: "", customArgs: "" } },
      "not a draft",
    ]),
  );
  assert.deepEqual(plain(context.loadUploadTabDrafts()), [
    {
      form: {
        selectedPath: "/media/Fictional Journey 2024",
        customArgs: "--anon",
      },
    },
  ]);

  context.saveUploadTabDrafts([]);
  assert.equal(stored.has(context.UPLOAD_TAB_DRAFTS_KEY), false);

  // Unavailable storage never breaks the page.
  context.window.localStorage = {
    getItem: () => {
      throw new Error("blocked");
    },
    setItem: () => {
      throw new Error("blocked");
    },
  };
  assert.deepEqual(plain(context.loadUploadTabDrafts()), []);
  context.saveUploadTabDrafts([{ form: { customArgs: "--anon" } }]);
});

test("a scheduled upload has its own tab status", () => {
  const context = setup();
  const runtime = context.getTabRuntime("tab-1");
  runtime.scheduled = true;
  context.updateTabRun("tab-1", { isExecuting: true });
  assert.equal(statusOf(context, "tab-1"), "scheduled");
  runtime.scheduled = false;
  context.refreshUploadTabStatus("tab-1");
  assert.equal(statusOf(context, "tab-1"), "running");
});

const ranPaths = (context, id, paths, status) => {
  const runtime = context.getTabRuntime(id);
  runtime.paths = paths;
  if (status === "running") {
    runtime.sessionRecord = `${id}-run`;
    context.updateTabRun(id, { isExecuting: true, sessionId: `${id}-run` });
  } else runtime.result = status;
};

test("a running tab is preferred over a finished one, then the newest finished", () => {
  const context = setup();
  context.addUploadTab();
  context.addUploadTab();
  ranPaths(context, "tab-1", ["/media/a.mkv"], "done");
  ranPaths(context, "tab-2", ["/media/a.mkv"], "running");
  ranPaths(context, "tab-3", ["/media/a.mkv", "/media/b.mkv"], "done");
  const find = (path) =>
    context.findUploadTabForPath(
      context.uploadTabs,
      context.tabRuntimeRef.current,
      path,
    );
  assert.equal(find("/media/a.mkv"), "tab-2");
  assert.equal(find("/media/b.mkv"), "tab-3");
  assert.equal(find("/media/other.mkv"), "");
});

test("the newest finished tab stays shown instead of alternating with an older one", () => {
  const context = setup();
  context.addUploadTab();
  ranPaths(context, "tab-1", ["/media/a.mkv"], "done");
  ranPaths(context, "tab-2", ["/media/a.mkv"], "done");

  assert.equal(context.openUploadTabForPath("/media/a.mkv"), false);
  assert.equal(context.activeTabIdRef.current, "tab-2");
  context.switchUploadTab("tab-1");
  assert.equal(context.openUploadTabForPath("/media/a.mkv"), true);
  assert.equal(context.activeTabIdRef.current, "tab-2");
});

test("a typed trailing separator still matches the tab that ran the folder", () => {
  const context = setup();
  context.addUploadTab();
  ranPaths(context, "tab-2", ["/media/Release/"], "done");
  context.switchUploadTab("tab-1");
  assert.equal(context.openUploadTabForPath("/media/Release"), true);
  assert.equal(context.activeTabIdRef.current, "tab-2");

  assert.equal(context.uploadPathKey("/"), "/");
  assert.equal(
    context.uploadPathKey("C:/Media/Release/"),
    "c:\\media\\release",
  );
  assert.equal(context.uploadPathKey("C:\\"), "c:\\");
});

test("a tab whose run never started does not claim the paths", () => {
  const context = setup();
  context.addUploadTab();
  // Paths without a result or a running session: the run was refused.
  context.getTabRuntime("tab-2").paths = ["/media/a.mkv"];
  context.switchUploadTab("tab-1");
  assert.equal(context.openUploadTabForPath("/media/a.mkv"), false);
  assert.equal(context.activeTabIdRef.current, "tab-1");
});

test("clicking an item jumps to the tab that ran it, including a queue tab", () => {
  const context = setup();
  context.addUploadTab();
  ranPaths(context, "tab-2", ["/media/a.mkv", "/media/b.mkv"], "done");
  context.switchUploadTab("tab-1");

  assert.equal(context.openUploadTabForPath("/media/b.mkv"), true);
  assert.equal(context.activeTabIdRef.current, "tab-2");

  // No other tab ran it: the click selects in the current tab as before.
  assert.equal(context.openUploadTabForPath("/media/new.mkv"), false);
  assert.equal(context.activeTabIdRef.current, "tab-2");
});

test("killing the only upload resets its tab and keeps the item selected", async () => {
  const context = setup();
  context.selectedPath = "/media/a.mkv";
  context.selectedPaths = [{ path: "/media/a.mkv", args: "--anon" }];
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

  await context.clearTerminal();
  // The killed run's server session is forgotten along with its tab.
  assert.deepEqual(plain(context.kills), [
    ["/api/kill", "tab-1-run"],
    ["/api/session_dismiss", "tab-1-run"],
  ]);
  assert.equal(context.uploadTabs.length, 1);
  assert.notEqual(context.uploadTabs[0].id, "tab-1");
  assert.equal(context.isExecuting, false);
  assert.equal(context.selectedPath, "/media/a.mkv");
  assert.deepEqual(plain(context.selectedPaths), [
    { path: "/media/a.mkv", args: "--anon" },
  ]);
  // The fresh tab has not run anything, so clicking the item selects it.
  assert.equal(context.openUploadTabForPath("/media/a.mkv"), false);
});

test("killing an upload closes its tab and moves the item to a free neighbour only", async () => {
  const context = setup();
  context.addUploadTab();
  context.addUploadTab();
  context.switchUploadTab("tab-1");
  // tab-2 is idle and empty, tab-3 has its own selection.
  context.getTabRuntime("tab-3").view.form.selectedPath = "/media/own.mkv";
  context.selectedPath = "/media/a.mkv";
  context.selectedPaths = [{ path: "/media/a.mkv", args: "" }];
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

  await context.clearTerminal();
  assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), [
    "tab-2",
    "tab-3",
  ]);
  assert.equal(context.activeTabIdRef.current, "tab-2");
  assert.equal(context.selectedPath, "/media/a.mkv");

  // Closing tab-2 lands on tab-3, which keeps its own selection.
  await context.closeUploadTab("tab-2");
  assert.equal(context.activeTabIdRef.current, "tab-3");
  assert.equal(context.selectedPath, "/media/own.mkv");
});

test("a closed tab's selection never replaces a running neighbour's queue", async () => {
  const context = setup();
  context.addUploadTab();
  const running = context.getTabRuntime("tab-2");
  ranPaths(context, "tab-2", [], "running");
  running.view.form.selectedPath = "";
  context.switchUploadTab("tab-1");
  context.selectedPath = "/media/a.mkv";

  await context.closeUploadTab("tab-1");
  assert.equal(context.activeTabIdRef.current, "tab-2");
  assert.equal(context.selectedPath, "");
});

test("closing a background tab leaves the visible selection alone", async () => {
  const context = setup();
  context.addUploadTab();
  context.switchUploadTab("tab-1");
  context.selectedPath = "/media/a.mkv";
  context.getTabRuntime("tab-2").view.form.selectedPath = "/media/b.mkv";

  await context.closeUploadTab("tab-2");
  assert.equal(context.activeTabIdRef.current, "tab-1");
  assert.equal(context.selectedPath, "/media/a.mkv");
});

test("clearing a finished tab keeps it open but forgets the run", async () => {
  const context = setup();
  context.addUploadTab();
  ranPaths(context, "tab-2", ["/media/a.mkv"], "done");

  await context.clearTerminal();
  assert.equal(context.uploadTabs.length, 2);
  assert.equal(context.activeTabIdRef.current, "tab-2");
  context.switchUploadTab("tab-1");
  assert.equal(context.openUploadTabForPath("/media/a.mkv"), false);
});

test("picking a new item on a finished tab replaces that tab in place", () => {
  const context = setup();
  context.addUploadTab();
  context.addUploadTab();
  context.switchUploadTab("tab-2");
  ranPaths(context, "tab-2", ["/media/a.mkv"], "done");
  context.getTabRuntime("tab-2").sessionRecord = "finished-session";

  context.replaceFinishedUploadTab("/media/b.mkv");
  const ids = context.uploadTabs.map((tab) => tab.id);
  assert.equal(ids.length, 3);
  assert.equal(ids[0], "tab-1");
  assert.equal(ids[2], "tab-3");
  const fresh = context.uploadTabs[1];
  assert.notEqual(fresh.id, "tab-2");
  assert.equal(fresh.number, 2);
  assert.equal(context.activeTabIdRef.current, fresh.id);
  assert.equal(context.getTabRuntime("tab-2"), undefined);
  assert.deepEqual(plain(context.kills), [
    ["/api/session_dismiss", "finished-session"],
  ]);
});

test("a failed tab is replaced too, but picking its own release keeps the results", () => {
  const context = setup();
  ranPaths(context, "tab-1", ["/media/a.mkv"], "error");

  context.replaceFinishedUploadTab("/media/a.mkv");
  assert.equal(context.activeTabIdRef.current, "tab-1");

  context.replaceFinishedUploadTab("/media/b.mkv");
  assert.notEqual(context.activeTabIdRef.current, "tab-1");
  assert.equal(context.uploadTabs.length, 1);
});

test("running and idle tabs are never replaced by picking an item", () => {
  const context = setup();
  context.replaceFinishedUploadTab("/media/b.mkv");
  assert.equal(context.activeTabIdRef.current, "tab-1");

  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");
  context.replaceFinishedUploadTab("/media/b.mkv");
  assert.equal(context.activeTabIdRef.current, "tab-1");
  assert.deepEqual(plain(context.kills), []);
});

test("a replaced finished tab keeps the arguments typed for the last upload", () => {
  const context = setup();
  ranPaths(context, "tab-1", ["/media/a.mkv"], "done");
  context.customArgs = "--anon --trackers BLU";
  context.selectedArgumentPreset = "my-preset";

  context.replaceFinishedUploadTab("/media/b.mkv");
  assert.notEqual(context.activeTabIdRef.current, "tab-1");
  assert.equal(context.customArgs, "--anon --trackers BLU");
  assert.equal(context.selectedArgumentPreset, "my-preset");
});

test("killing the only upload keeps its arguments; a plain reset clears them", async () => {
  const context = setup();
  context.selectedPath = "/media/a.mkv";
  context.customArgs = "--anon";
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

  await context.clearTerminal();
  assert.equal(context.customArgs, "--anon");
  assert.equal(context.selectedPath, "/media/a.mkv");

  await context.closeUploadTab(context.activeTabIdRef.current);
  assert.equal(context.customArgs, "");
});

test("killing an upload never overwrites a neighbour's own arguments", async () => {
  const context = setup();
  context.addUploadTab();
  context.switchUploadTab("tab-1");
  context.getTabRuntime("tab-2").view.form.customArgs = "--debug";
  context.customArgs = "--anon";
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

  await context.clearTerminal();
  // tab-2 cannot take --anon whole, so the killed tab is reset in place.
  assert.equal(context.uploadTabs.length, 2);
  assert.equal(context.uploadTabs[1].id, "tab-2");
  assert.notEqual(context.activeTabIdRef.current, "tab-1");
  assert.notEqual(context.activeTabIdRef.current, "tab-2");
  assert.equal(context.customArgs, "--anon");
  assert.equal(context.getTabRuntime("tab-2").view.form.customArgs, "--debug");
});

test("killing an upload next to a busy tab keeps its items and arguments in place", async () => {
  const context = setup();
  context.addUploadTab();
  ranPaths(context, "tab-2", ["/media/other.mkv"], "running");
  context.switchUploadTab("tab-1");
  context.selectedPath = "/media/a.mkv";
  context.selectedPaths = [{ path: "/media/a.mkv", args: "" }];
  context.customArgs = "--anon";
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

  await context.clearTerminal();
  const ids = context.uploadTabs.map((tab) => tab.id);
  assert.equal(ids.length, 2);
  assert.equal(ids[1], "tab-2");
  assert.equal(context.activeTabIdRef.current, ids[0]);
  assert.equal(context.uploadTabs[0].number, 1);
  assert.equal(context.selectedPath, "/media/a.mkv");
  assert.equal(context.customArgs, "--anon");
  assert.equal(context.getTabRuntime("tab-2").run.isExecuting, true);
});

test("a tab added while a kill is pending stays in the tab bar", async () => {
  const context = setup();
  context.selectedPath = "/media/a.mkv";
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");
  let finishKill;
  context.apiFetch = (url, options) => {
    context.kills.push([url, JSON.parse(options.body).session_id]);
    return new Promise((resolve) => {
      finishKill = () => resolve({ ok: true });
    });
  };

  const killing = context.clearTerminal();
  context.addUploadTab();
  const added = context.activeTabIdRef.current;
  finishKill();
  await killing;

  const ids = context.uploadTabs.map((tab) => tab.id);
  assert.equal(ids.length, 2);
  assert.ok(ids.includes(added));
  assert.ok(!ids.includes("tab-1"));
  // The new tab stays shown; the killed tab keeps its item in the background.
  assert.equal(context.activeTabIdRef.current, added);
  const reset = context.getTabRuntime(ids.find((id) => id !== added));
  assert.equal(reset.view.form.selectedPath, "/media/a.mkv");
});

test("a kill that completes late leaves a newer run in the same tab alone", async () => {
  for (const newerSessionId of ["", "tab-1-newer"]) {
    const context = setup();
    context.selectedPath = "/media/a.mkv";
    ranPaths(context, "tab-1", ["/media/a.mkv"], "running");
    let finishKill;
    context.apiFetch = (url, options) => {
      context.kills.push([url, JSON.parse(options.body).session_id]);
      return new Promise((resolve) => {
        finishKill = () => resolve({ ok: true });
      });
    };

    const killing = context.clearTerminal();
    // The aborted run ends in the browser, then a new one starts in this tab
    // (still preparing its queue, or already running).
    context.updateTabRun("tab-1", { isExecuting: false, sessionId: "" });
    context.updateTabRun("tab-1", {
      isExecuting: true,
      sessionId: newerSessionId,
    });
    finishKill();
    await killing;

    assert.deepEqual(plain(context.kills), [["/api/kill", "tab-1-run"]]);
    assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), ["tab-1"]);
    const runtime = context.getTabRuntime("tab-1");
    assert.equal(runtime.run.isExecuting, true);
    assert.equal(runtime.run.sessionId, newerSessionId);
  }
});

test("a queue ticked on a finished tab moves to the replacement tab", () => {
  const context = setup();
  ranPaths(context, "tab-1", ["/media/a.mkv"], "done");
  context.selectedPath = "/media/b.mkv";
  context.selectedPaths = [
    { path: "/media/b.mkv", args: "" },
    { path: "/media/c.mkv", args: "" },
  ];

  context.replaceFinishedUploadTab("/media/folder");
  assert.notEqual(context.activeTabIdRef.current, "tab-1");
  assert.deepEqual(plain(context.selectedPaths.map((item) => item.path)), [
    "/media/b.mkv",
    "/media/c.mkv",
  ]);
});

test("the queue that just finished is not carried to the replacement tab", () => {
  const context = setup();
  ranPaths(context, "tab-1", ["/media/a.mkv", "/media/b.mkv"], "done");
  context.selectedPaths = [
    { path: "/media/a.mkv", args: "" },
    { path: "/media/b.mkv", args: "" },
  ];

  context.replaceFinishedUploadTab("/media/c.mkv");
  assert.notEqual(context.activeTabIdRef.current, "tab-1");
  assert.deepEqual(plain(context.selectedPaths), []);
});

test("a restored tab without its paths keeps its results when an item is picked", () => {
  const context = setup();
  const runtime = context.getTabRuntime("tab-1");
  runtime.result = "done";
  runtime.sessionRecord = "restored-session";

  context.replaceFinishedUploadTab("/media/a.mkv");
  assert.equal(context.activeTabIdRef.current, "tab-1");
  assert.deepEqual(plain(context.kills), []);
});

test("a kill the server refuses keeps the tab, its run and its selection", async () => {
  for (const kill of [
    async () => ({ ok: false, status: 500 }),
    async () => {
      throw new Error("offline");
    },
  ]) {
    const context = setup();
    context.addUploadTab();
    context.switchUploadTab("tab-1");
    context.selectedPath = "/media/a.mkv";
    ranPaths(context, "tab-1", ["/media/a.mkv"], "running");
    const runtime = context.getTabRuntime("tab-1");
    runtime.output.appendChild({ textContent: "upload output" });
    runtime.controller = new AbortController();
    context.apiFetch = kill;

    await context.clearTerminal();
    assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), [
      "tab-1",
      "tab-2",
    ]);
    assert.equal(context.getTabRuntime("tab-1"), runtime);
    assert.equal(context.activeTabIdRef.current, "tab-1");
    assert.equal(context.selectedPath, "/media/a.mkv");
    assert.equal(runtime.sessionRecord, "tab-1-run");
    assert.equal(runtime.controller.signal.aborted, false);
    assert.deepEqual(plain(runtime.paths), ["/media/a.mkv"]);
    assert.equal(runtime.output.children[0].textContent, "upload output");
    assert.match(
      runtime.output.children.at(-1).textContent,
      /Could not stop the process/,
    );
  }
});

test("a kill that completes late leaves a newer finished run's results alone", async () => {
  const context = setup();
  context.selectedPath = "/media/a.mkv";
  ranPaths(context, "tab-1", ["/media/a.mkv"], "running");
  let finishKill;
  context.apiFetch = (url, options) => {
    context.kills.push([url, JSON.parse(options.body).session_id]);
    return new Promise((resolve) => {
      finishKill = () => resolve({ ok: true });
    });
  };

  const killing = context.clearTerminal();
  // The aborted run ends in the browser; a newer run starts and finishes.
  context.updateTabRun("tab-1", { isExecuting: false, sessionId: "" });
  const runtime = context.getTabRuntime("tab-1");
  runtime.sessionRecord = "tab-1-newer";
  runtime.paths = ["/media/b.mkv"];
  runtime.result = "done";
  finishKill();
  await killing;

  assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), ["tab-1"]);
  assert.equal(context.getTabRuntime("tab-1"), runtime);
  assert.equal(runtime.result, "done");
  assert.equal(runtime.sessionRecord, "tab-1-newer");
  assert.deepEqual(plain(runtime.paths), ["/media/b.mkv"]);
});

test("an execution the server refuses does not claim its release paths", async () => {
  const context = setup();
  context.addUploadTab();
  // tab-2 had shown an earlier run of another release.
  ranPaths(context, "tab-2", ["/media/old.mkv"], "done");
  context.apiFetch = async () => ({
    ok: false,
    status: 500,
    text: async () => "boom",
  });

  const started = await context.executeSinglePath(
    "/tmp/queue.json",
    "session-refused",
    "",
    "tab-2",
    "a",
    ["/media/a.mkv"],
  );
  assert.equal(started, false);
  const runtime = context.getTabRuntime("tab-2");
  assert.equal(runtime.result, "error");
  assert.deepEqual(plain(runtime.paths), []);

  context.switchUploadTab("tab-1");
  assert.equal(context.openUploadTabForPath("/media/a.mkv"), false);
  assert.equal(context.openUploadTabForPath("/media/old.mkv"), false);
  assert.equal(context.activeTabIdRef.current, "tab-1");
});

for (const [label, events, accepted] of [
  ["refused", [{ type: "error", data: "Invalid execution arguments" }], false],
  ["scheduled", [{ type: "scheduled" }], true],
  [
    "started",
    [{ type: "replay_done" }, { type: "finished", exit_code: 0 }],
    true,
  ],
]) {
  test(`release path matching for a ${label} execution stream`, async () => {
    const context = setup();
    context.addUploadTab();
    context.apiFetch = async () =>
      new Response(
        events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
      );
    context.followScheduledSession = async (_tabId, _controller, result) =>
      result;
    context.finishTabSession = async (tabId, _controller, result) => {
      context.getTabRuntime(tabId).result = result.error ? "error" : "done";
      return !result.error;
    };

    const path = "/media/a.mkv";
    assert.equal(
      await context.executeSinglePath(path, "session-a", "", "tab-2", "a", [
        path,
      ]),
      accepted,
    );
    assert.deepEqual(
      plain(context.getTabRuntime("tab-2").paths),
      accepted ? [path] : [],
    );
    context.switchUploadTab("tab-1");
    assert.equal(context.openUploadTabForPath(path), accepted);
  });
}

for (const result of ["done", "error"]) {
  test(`killing or closing a tab never carries form data into a ${result} neighbour`, async () => {
    const context = setup();
    context.addUploadTab();
    const finished = context.getTabRuntime("tab-2");
    ranPaths(context, "tab-2", ["/media/finished.mkv"], result);
    context.switchUploadTab("tab-1");
    context.selectedPath = "/media/a.mkv";
    context.selectedPaths = [{ path: "/media/a.mkv", args: "" }];
    context.customArgs = "--anon";
    context.selectedArgumentPreset = "my-preset";
    ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

    // Killing tab-1 must reset it in place instead of dumping its form onto tab-2.
    await context.clearTerminal();
    const ids = context.uploadTabs.map((tab) => tab.id);
    assert.equal(ids.length, 2);
    assert.equal(ids[1], "tab-2");
    assert.equal(context.activeTabIdRef.current, ids[0]);
    assert.equal(context.selectedPath, "/media/a.mkv");
    assert.equal(context.customArgs, "--anon");
    assert.equal(context.selectedArgumentPreset, "my-preset");
    assert.equal(finished.view.form.selectedPath, "");
    assert.deepEqual(plain(finished.view.form.selectedPaths), []);
    assert.equal(finished.view.form.customArgs, "");
    assert.equal(finished.view.form.selectedArgumentPreset, "");
    assert.equal(finished.result, result);

    // Direct carry helpers also refuse finished targets.
    context.carryTabArguments("tab-2", {
      customArgs: "--debug",
      selectedArgumentPreset: "other",
    });
    context.carryTabSelection("tab-2", {
      selectedPath: "/media/b.mkv",
      selectedPaths: [{ path: "/media/b.mkv", args: "" }],
      manualPathsText: "/media/b.mkv",
    });
    assert.equal(finished.view.form.selectedPath, "");
    assert.deepEqual(plain(finished.view.form.selectedPaths), []);
    assert.equal(finished.view.form.manualPathsText, null);
    assert.equal(finished.view.form.customArgs, "");
    assert.equal(finished.view.form.selectedArgumentPreset, "");

    // Plain closing the replacement tab switches to tab-2 without overwriting its form.
    context.manualPathsText = "/media/a.mkv";
    await context.closeUploadTab(ids[0]);
    assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), ["tab-2"]);
    assert.equal(context.activeTabIdRef.current, "tab-2");
    assert.equal(context.selectedPath, "");
    assert.deepEqual(plain(context.selectedPaths), []);
    assert.equal(context.manualPathsText, null);
    assert.equal(context.customArgs, "");
    assert.equal(context.selectedArgumentPreset, "");
  });
}

for (const result of ["done", "error"]) {
  test(`clearing a ${result} tab resets its status and lets it accept carried form data`, async () => {
    const context = setup();
    context.addUploadTab();
    ranPaths(context, "tab-2", ["/media/finished.mkv"], result);
    context.refreshUploadTabStatus("tab-2");
    assert.equal(statusOf(context, "tab-2"), result);

    await context.clearTerminal();
    const cleared = context.getTabRuntime("tab-2");
    assert.equal(cleared.result, "");
    assert.equal(statusOf(context, "tab-2"), "idle");
    assert.equal(
      context.canTakeTabForm(
        "tab-2",
        {
          selectedPath: "/media/a.mkv",
          selectedPaths: [{ path: "/media/a.mkv", args: "" }],
          manualPathsText: null,
        },
        { customArgs: "--anon", selectedArgumentPreset: "my-preset" },
      ),
      true,
    );

    // Killing tab-1 now closes it and carries its form into the cleared neighbour.
    context.switchUploadTab("tab-1");
    context.selectedPath = "/media/a.mkv";
    context.selectedPaths = [{ path: "/media/a.mkv", args: "" }];
    context.customArgs = "--anon";
    context.selectedArgumentPreset = "my-preset";
    ranPaths(context, "tab-1", ["/media/a.mkv"], "running");

    await context.clearTerminal();
    assert.deepEqual(plain(context.uploadTabs.map((tab) => tab.id)), ["tab-2"]);
    assert.equal(context.activeTabIdRef.current, "tab-2");
    assert.equal(context.selectedPath, "/media/a.mkv");
    assert.deepEqual(plain(context.selectedPaths), [
      { path: "/media/a.mkv", args: "" },
    ]);
    assert.equal(context.customArgs, "--anon");
    assert.equal(context.selectedArgumentPreset, "my-preset");
  });
}

test("a late kill rejection does not append an error into a newer run in the same tab", async () => {
  for (const transition of [
    (context) => {
      context.updateTabRun("tab-1", { isExecuting: false, sessionId: "" });
      context.updateTabRun("tab-1", { isExecuting: true, sessionId: "" });
    },
    (context) => {
      context.updateTabRun("tab-1", { isExecuting: false, sessionId: "" });
      context.updateTabRun("tab-1", {
        isExecuting: true,
        sessionId: "tab-1-newer",
      });
    },
    (context) => {
      context.updateTabRun("tab-1", { isExecuting: false, sessionId: "" });
      const runtime = context.getTabRuntime("tab-1");
      runtime.sessionRecord = "tab-1-newer";
      runtime.result = "done";
    },
  ]) {
    const context = setup();
    context.console = { ...console, error: () => {} };
    ranPaths(context, "tab-1", ["/media/a.mkv"], "running");
    let failKill;
    context.apiFetch = () =>
      new Promise((_resolve, reject) => {
        failKill = () => reject(new Error("network timeout"));
      });

    const killing = context.clearTerminal();
    transition(context);
    const runtime = context.getTabRuntime("tab-1");
    runtime.output.replaceChildren();
    runtime.output.appendChild({ textContent: "newer run output" });

    failKill();
    await killing;

    assert.deepEqual(
      runtime.output.children.map((child) => child.textContent),
      ["newer run output"],
    );
  }
});

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const fs = require("node:fs");
const vm = require("node:vm");
const js = path.join(__dirname, "../web_ui/static/js");
const fromUI = require("node:module").createRequire(
  path.join(js, "package.json"),
);
const React = fromUI("react");
const { act, create } = fromUI("react-test-renderer");
const babel = fromUI("@babel/core");
const ui = { window: { crypto: require("node:crypto").webcrypto }, React };
for (const file of ["config_save.js", "config_routing.js"]) {
  vm.runInNewContext(
    babel.transformFileSync(path.join(js, file), {
      presets: [fromUI.resolve("@babel/preset-react")],
    }).code,
    ui,
  );
}
const settings = {
  success: true,
  enabled: true,
  types: ["MOVIE", "TV", "ANIME", "BOOK"],
  url: "https://example.invalid/",
  ca_file: "",
  has_key: true,
  named: ["direct"],
  instances: {
    "qui:1": { types: { MOVIE: {} } },
    direct: { types: { TV: {} } },
  },
};
const text = (node) =>
  typeof node === "string" ? node : node.children.map(text).join("");
const control = (root, name) =>
  root
    .findAllByType("label")
    .find((n) => n.children[0] === name || text(n) === name)
    .find((n) => ["input", "select", "textarea"].includes(n.type));
const change = (input, value) =>
  act(() => input.props.onChange({ target: { value, checked: value } }));
const click = async (root, label) =>
  act(async () => {
    const button = root.findAllByType("button").find((n) => text(n) === label);
    assert.ok(button, label);
    assert.ok(!button.props.disabled);
    await button.props.onClick();
  });
async function render(override = {}, reply = {}) {
  const calls = [];
  const state = { ...settings, ...override };
  const apiFetch = async (url, { body }) => {
    const data = JSON.parse(body);
    calls.push(data);
    assert.equal(
      url,
      data.action === "save"
        ? "/api/config_routing_save"
        : "/api/config_routing",
    );
    if (reply[data.action]) return reply[data.action];
    if (data.action === "discover")
      return Response.json({
        success: true,
        version: "1",
        instances: {
          "qui:1": { name: "Movies", online: true },
          "qui:2": { name: "Remote", online: false },
        },
      });
    if (data.action === "preview")
      return Response.json({ success: true, media: "TV", client: "direct" });
    if (data.action === "save")
      return Response.json({ success: true, has_key: Boolean(data.url) });
    return Response.json(state);
  };
  let model, view;
  const Panel = ({
    visible = true,
    renamed = new Map(),
    removed = new Set(),
  }) => {
    model = ui.window.useRoutingSettings(apiFetch, "/api", renamed, removed);
    return visible
      ? React.createElement(ui.window.UARouting, { routing: model })
      : null;
  };
  await act(async () => {
    view = create(React.createElement(Panel));
  });
  return {
    root: view.root,
    calls,
    model: () => model,
    update: (props) =>
      act(async () => view.update(React.createElement(Panel, props))),
  };
}

function expand(root, name) {
  const details = root
    .findAllByType("details")
    .find((n) => text(n).startsWith(name));
  act(() => details.props.onToggle({ currentTarget: { open: true } }));
  return details;
}

test("opening the tab never requests discovery or step-up authentication", async () => {
  const { root, calls } = await render();
  assert.deepEqual(calls, [{ action: "load" }]);
  await click(root, "Refresh instances");
  assert.match(text(root), /Online/);
  assert.match(text(root), /Offline/);
});
test("media chips flag overlap and missing assignments, filters stay collapsed", async () => {
  const { root } = await render();
  const direct = root
    .findAllByType("section")
    .find((n) => text(n).startsWith("direct"));
  change(control(direct, "Movies"), true);
  assert.match(text(root), /Overlap.*Movies/);
  assert.match(text(root), /Unassigned.*Books/);
  const priority = control(expand(direct, "Movies overrides"), "Priority");
  assert.equal(priority.props.step, 1);
  assert.equal(priority.parent.parent.parent.type, "details");
  change(priority, 2);
  assert.doesNotMatch(text(root), /Overlap.*Movies/);
});
test("preview sends metadata and rules only, with a single anime control", async () => {
  const { root, calls } = await render();
  const media = control(root, "Media");
  assert.ok(media.props.className.includes("ua-config-select"));
  assert.ok(
    !media.findAllByType("option").some((n) => n.props.value === "ANIME"),
  );
  change(media, "TV");
  change(control(root, "Qui server URL"), "https://new.invalid");
  change(control(root, "Native API key"), "mock");
  await click(root, "Preview route");
  const preview = calls.at(-1);
  assert.deepEqual(Object.keys(preview).sort(), [
    "action",
    "instances",
    "sample",
  ]);
  assert.equal(preview.sample.media, "TV");
});
test("editing a populated address clears a typed key and retiring it removes native IDs", async () => {
  const { root, calls, model } = await render();
  change(control(root, "Native API key"), "mock");
  change(control(root, "Qui server URL"), "https://new.invalid");
  assert.equal(control(root, "Native API key").props.value, "");
  change(control(root, "Qui server URL"), "");
  assert.doesNotMatch(text(root), /qui:1/);
  await act(async () => model().save());
  assert.deepEqual(Object.keys(calls.at(-1).instances), ["direct"]);
  assert.ok(!calls.at(-1).api_key);
});
test("a Qui ID without a saved card renders before discovery", async () => {
  const { root, calls } = await render({ named: ["qui:2"], instances: {} });
  assert.match(text(root), /qui:2/);
  assert.match(text(root), /Refresh to check/);
  assert.deepEqual(
    calls.map((call) => call.action),
    ["load"],
  );
});

test("missing cards can be removed, and invalid settings have an explicit reset", async () => {
  const { root } = await render({ instances: { retired: { types: {} } } });
  await click(root, "Remove card");
  assert.doesNotMatch(text(root), /retired/);
  const invalid = await render({
    invalid: true,
  });
  assert.match(text(invalid.root), /Invalid routing settings/);
  await click(invalid.root, "Reset routing");
  assert.equal(invalid.model().dirty, true);
  assert.deepEqual(invalid.calls, [{ action: "load" }]);
});
for (const status of [429, 502]) {
  test(
    "discovery reports non-JSON HTTP " + status + " with a safe message",
    async () => {
      const { root } = await render(
        { enabled: false },
        { discover: new Response("<h1>gateway</h1>", { status }) },
      );
      await click(root, "Refresh instances");
      assert.match(
        text(root),
        status === 429 ? /Too many requests/ : /HTTP 502/,
      );
      assert.doesNotMatch(text(root), /gateway|SyntaxError/);
    },
  );
}

test("normalizes blank path lines and validates priority before preview or save", async () => {
  const { root, calls, model } = await render();
  const rule = expand(root, "Movies overrides");
  change(control(rule, "Upload Assistant roots"), " /library \n\n/archive\n");
  change(control(rule, "Client roots"), " /remote\n/archive\n");
  change(control(rule, "Priority"), "1.5");
  await click(root, "Preview route");
  assert.match(text(root), /Priority must be a whole number/);
  await assert.rejects(model().save(), /Priority must be a whole number/);
  assert.equal(calls.length, 1);
  change(control(rule, "Priority"), "-2");
  change(control(rule, "Cross-seeding"), "false");
  change(control(rule, "Match existing content"), "require");
  change(control(rule, "Use tracker as tag"), "true");
  change(control(rule, "Content layout"), "NoSubfolder");
  assert.doesNotMatch(text(rule), /Super-seed trackers/);
  const tv = expand(root, "TV shows overrides");
  change(control(tv, "Super-seed trackers (comma-separated)"), "A, B");
  await click(root, "Preview route");
  await act(async () => model().save());
  const saved = calls.at(-1).instances;
  assert.deepEqual(saved, calls.at(-2).instances);
  assert.deepEqual(saved.direct.types.TV.super_seed_trackers, ["A", "B"]);
  assert.deepEqual(saved["qui:1"].types.MOVIE, {
    local_path: ["/library", "/archive"],
    remote_path: ["/remote", "/archive"],
    priority: -2,
    cross_seed: false,
    match_existing_content: "require",
    use_tracker_as_tag: true,
    content_layout: "NoSubfolder",
  });
});

test("verified cross-seeds default to stopped and support inherited and explicit choices", async () => {
  const { root, calls, model } = await render();
  const label = "Start verified cross-seeds";
  const defaults = expand(root, "Instance defaults");
  const movies = expand(root, "Movies overrides");
  assert.equal(control(defaults, label).props.value, "false");
  assert.equal(control(movies, label).props.value, "");
  change(control(defaults, label), "true");
  assert.match(text(defaults), /exclusive control/);
  change(control(movies, label), "false");
  assert.doesNotMatch(text(movies), /exclusive control/);
  await act(async () => model().save());
  const saved = calls.at(-1).instances;
  assert.equal(saved["qui:1"].defaults.start_cross_seeds, true);
  assert.equal(saved["qui:1"].types.MOVIE.start_cross_seeds, false);

  const reload = await render({ instances: saved });
  const rule = expand(reload.root, "Movies overrides");
  assert.equal(
    control(expand(reload.root, "Instance defaults"), label).props.value,
    "true",
  );
  assert.equal(control(rule, label).props.value, "false");
  change(control(rule, label), "");
  change(control(rule, "Cross-seeding"), "false");
  assert.doesNotMatch(text(rule), /Start verified cross-seeds/);
  change(control(rule, "Cross-seeding"), "");
  await act(async () => reload.model().save());
  const card = reload.calls.at(-1).instances["qui:1"];
  assert.equal(card.defaults.start_cross_seeds, true);
  assert.deepEqual(card.types.MOVIE, {});
});

test("preview explains conditional placement before the mapped directory", async () => {
  const { root } = await render(
    {},
    {
      preview: Response.json({
        success: true,
        media: "TV",
        client: "direct",
        placement:
          "Prefer a complete existing copy. Fallback hardlink directory",
        path: "/uploads/FICT",
      }),
    },
  );
  await click(root, "Preview route");
  assert.match(text(root), /existing copy.*hardlink.*\/uploads\/FICT/);
});

test("cross-seed preview shows the effective start policy", async () => {
  const reply = {};
  const { root } = await render({}, reply);
  change(control(root, "Cross-seed"), true);
  for (const start of [true, false]) {
    reply.preview = Response.json({
      success: true,
      media: "MOVIE",
      client: "qui:1",
      start_cross_seeds: start,
    });
    await click(root, "Preview route");
    assert.match(
      text(root),
      start ? /Start after verification/ : /Keep stopped/,
    );
  }
});

test("changing Qui servers never reuses saved credentials or numeric assignments", async () => {
  const { root, calls, model } = await render();
  change(control(root, "Qui server URL"), "  https://example.invalid/// ");
  await click(root, "Refresh instances");
  assert.equal(calls.at(-1).api_key, "");
  assert.equal(calls.at(-1).url, "https://example.invalid");
  assert.equal(control(root, "Movies").props.checked, true);
  change(control(root, "Qui server URL"), "https://new.invalid");
  await click(root, "Refresh instances");
  assert.equal(calls.length, 2);
  assert.match(text(root), /Enter a native API key/);
  change(control(root, "Native API key"), "mock");
  await click(root, "Refresh instances");
  assert.equal(control(root, "Movies").props.checked, false);
  await act(async () => model().save());
  assert.deepEqual(Object.keys(calls.at(-1).instances), ["direct"]);
  assert.equal(control(root, "Native API key").props.value, "");
  change(control(root, "CA certificate file"), "/cert.pem");
  await click(root, "Refresh instances");
  assert.equal(calls.length, 4);
  change(control(root, "Native API key"), "mock");
  await click(root, "Refresh instances");
  assert.equal(calls.at(-1).ca_file, "/cert.pem");
});

test("saved names survive a pending rename and deletion requires explicit removal", async () => {
  const { root, update, model, calls } = await render();
  const renamed = new Map([["direct", "new name"]]);
  await update({ renamed });
  assert.match(text(root), /new name/);
  const rule = expand(root, "TV shows overrides");
  change(control(rule, "Tags"), "series");
  await act(async () => model().save());
  assert.equal(calls.at(-1).instances.direct.types.TV.qbit_tag, "series");
  await update({ removed: new Set(["direct"]) });
  assert.equal(model().blockedRemoval, "direct");
  await click(root, "Remove card");
  assert.equal(model().blockedRemoval, undefined);
  act(() => model().discard());
  assert.equal(model().blockedRemoval, "direct");
});

test("empty category and tags can override defaults or return to inheritance", async () => {
  const { root, model, calls } = await render({
    instances: {
      direct: {
        defaults: { qbit_cat: "series", qbit_tag: "tv" },
        types: { TV: {} },
      },
    },
  });
  const rule = expand(root, "TV shows overrides");
  for (const label of [
    "Category",
    "Tags",
    "Cross-seed category",
    "Cross-seed tags",
  ]) {
    change(control(rule, label), "custom");
    change(control(rule, label), "");
    assert.equal(control(rule, label).props.placeholder, "None");
  }
  await act(async () => model().save());
  const values = () => calls.at(-1).instances.direct.types.TV;
  assert.equal(values().qbit_cat, "");
  assert.equal(values().qbit_tag, "");
  assert.equal(values().qbit_cross_cat, "");
  assert.equal(values().qbit_cross_tag, "");
  await click(control(rule, "Category").parent.parent, "Inherit");
  await click(control(rule, "Cross-seed tags").parent.parent, "Inherit");
  await act(async () => model().save());
  assert.equal(values().qbit_cat, undefined);
  assert.equal(values().qbit_tag, "");
  assert.equal(values().qbit_cross_cat, "");
  assert.equal(values().qbit_cross_tag, undefined);
});

// Exercise the actual top-bar callbacks independently of unrelated settings.
const app = fs.readFileSync(path.join(js, "config_app.js"), "utf8");
const page = babel
  .parseSync(app, { parserOpts: { plugins: ["jsx"] } })
  .program.body.find((n) => n.id?.name === "ConfigApp");
function callbacks(routing, overrides = {}) {
  const context = vm.createContext({
    routing,
    window: ui.window,
    pendingChanges: new Map(),
    pendingRemovedTorrentClients: new Set(),
    pendingTorrentClients: new Map(),
    pendingRenamedTorrentClients: new Map(),
    pendingRemovedTrackers: new Set(),
    pendingArrInstanceIds: new Set(),
    pendingFieldChangeCount: 0,
    overrideDrafts: { current: new Map() },
    setPendingChanges() {},
    setPendingRenamedTorrentClients() {},
    setPendingTorrentClients() {},
    setPendingRemovedTorrentClients() {},
    setPendingRemovedTrackers() {},
    torrentClientReferences: () => [],
    setIsSaving() {},
    setStatusWithClear() {},
    ...overrides,
  });
  const handler = (name) => {
    const { init } = page.body.body
      .flatMap((n) => n.declarations || [])
      .find((d) => d.id.name === name);
    return vm.runInContext(
      "(" + app.slice(init.start, init.end) + ")",
      context,
    );
  };
  context.replaceClientNameInValue = handler("replaceClientNameInValue");
  context.pendingChangeCount = handler("pendingChangeCount");
  return {
    count: context.pendingChangeCount,
    save: handler("saveAllChanges"),
    discard: handler("discardPendingSummary"),
  };
}
test("Save Config owns the routing draft across tab changes, retry and discard", async () => {
  const replies = { save: new Response("gateway", { status: 502 }) };
  const { root, calls, update, model } = await render({}, replies);
  assert.equal(callbacks(model()).count, 0);
  change(control(root, "Native API key"), "mock");
  await update({ visible: false });
  assert.equal(callbacks(model()).count, 1);
  const messages = [];
  await act(async () =>
    callbacks(model(), { setStatusWithClear: (m) => messages.push(m) }).save(),
  );
  assert.match(messages.at(-1), /HTTP 502/);
  assert.ok(model().dirty);
  await update({ visible: true });
  assert.equal(control(root, "Native API key").props.value, "mock");
  delete replies.save;
  await update({ visible: false });
  await act(async () => callbacks(model()).save());
  assert.equal(callbacks(model()).count, 0);
  await update({ visible: true });
  assert.equal(control(root, "Native API key").props.value, "");
  change(control(root, "Enable routing"), false);
  act(() => callbacks(model()).discard({ kind: "routing" }));
  assert.equal(control(root, "Enable routing").props.checked, true);
  assert.deepEqual(
    calls.map((c) => c.action),
    ["load", "save", "save"],
  );
});

test("Save Config activates routing and updates its client through a single write request", async () => {
  const { root, model, calls } = await render({ enabled: false });
  change(control(root, "Enable routing"), true);
  const path = ["TORRENT_CLIENTS", "direct", "qbit_url"];
  const value = "https://new.invalid";
  const requests = [];
  const messages = [];
  const page = callbacks(model(), {
    pendingChanges: new Map([[path.join("/"), { path, value }]]),
    pendingFieldChangeCount: 1,
    sections: [],
    API_BASE: "/api",
    setStatusWithClear: (m) => messages.push(m),
    loadConfigOptions: async () => {},
    apiFetch: async (url) => requests.push(url),
  });
  await act(async () => page.save());
  assert.equal(messages.at(-1), "Saved");
  assert.deepEqual(requests, []);
  assert.deepEqual(
    calls.map((c) => c.action),
    ["load", "save", "load"],
  );
  assert.equal(calls[1].enabled, true);
  assert.deepEqual(calls[1].updates, [{ path, value, remove: false }]);
  assert.equal(model().dirty, false);
});

test("Save Config sends routing and renamed client edits together and retains a failed draft", async () => {
  const replies = {
    save: Response.json({ success: false, error: "bad path" }),
  };
  const { root, model, calls, update } = await render(
    { enabled: false },
    replies,
  );
  const renamed = new Map([["direct", "films"]]);
  await update({ renamed });
  change(control(root, "Enable routing"), true);
  const path = ["TORRENT_CLIENTS", "films", "qbit_url"];
  const value = "https://new.invalid";
  const requests = [];
  const messages = [];
  const page = callbacks(model(), {
    pendingRenamedTorrentClients: renamed,
    pendingChanges: new Map([[path.join("/"), { path, value }]]),
    pendingFieldChangeCount: 1,
    sections: [],
    API_BASE: "/api",
    setStatusWithClear: (m) => messages.push(m),
    apiFetch: async (url) => {
      requests.push(url);
      return Response.json({ success: true });
    },
  });
  await act(async () => page.save());
  assert.equal(messages.at(-1), "bad path");
  assert.deepEqual(requests, []);
  assert.equal(calls.at(-1).enabled, true);
  assert.deepEqual(calls.at(-1).updates, [{ path, value, remove: false }]);
  assert.deepEqual(calls.at(-1).renames, [
    { old_name: "direct", new_name: "films" },
  ]);
  assert.deepEqual(calls.at(-1).instances.direct, settings.instances.direct);
  assert.equal(calls.at(-1).instances.films, undefined);
  assert.ok(model().dirty);
  assert.ok(model().instances.direct);
  assert.equal(control(root, "Enable routing").props.checked, true);

  // The save may have committed before the error reached the browser.
  replies.load = Response.json({
    ...settings,
    named: ["films"],
    instances: { films: settings.instances.direct },
  });
  await act(async () => callbacks(model()).discard({ kind: "routing" }));
  assert.equal(calls.at(-1).action, "load");
  assert.equal(model().dirty, false);
  assert.deepEqual(model().instances.films, settings.instances.direct);
  assert.equal(model().instances.direct, undefined);
});

test("Save Config removes an orphan card before reusing its name in the same save", async () => {
  const { root, calls, model, update } = await render({
    instances: { ...settings.instances, films: { types: { BOOK: {} } } },
  });
  const renamed = new Map([["direct", "films"]]);
  await click(root, "Remove card");
  await update({ renamed });
  const requests = [];
  const page = callbacks(model(), {
    pendingRenamedTorrentClients: renamed,
    pendingTorrentClients: new Map([["direct", "qbit"]]),
    API_BASE: "/api",
    apiFetch: async (url) => requests.push(url),
    loadConfigOptions: async () => {},
  });
  await act(async () => page.save());
  assert.deepEqual(requests, []);
  assert.deepEqual(
    calls.map((c) => c.action),
    ["load", "save", "load"],
  );
  assert.deepEqual(calls[1].instances, settings.instances);
  assert.deepEqual(calls[1].renames, [
    { old_name: "direct", new_name: "films" },
  ]);
  assert.deepEqual(calls[1].additions, [{ name: "direct", template: "qbit" }]);
});

test("routing retries send the same operation ID after a lost response", async () => {
  const replies = { save: new Response("gateway", { status: 502 }) };
  const { model, root, calls } = await render({}, replies);
  change(control(root, "Enable routing"), false);
  const pending = {
    pendingRenamedTorrentClients: new Map([["direct", "films"]]),
    pendingTorrentClients: new Map([["direct", "qbittorrent"]]),
    loadConfigOptions: async () => {},
  };
  await act(async () => callbacks(model(), pending).save());
  assert.equal(model().dirty, true);
  delete replies.save;
  await act(async () => callbacks(model(), pending).save());
  const saves = calls.filter((entry) => entry.action === "save");
  assert.equal(saves.length, 2);
  assert.match(saves[0].operation_id, /^[a-f0-9]{32}$/);
  assert.deepEqual(saves[0], saves[1]);
  assert.equal(model().dirty, false);
});

test("a failed removal keeps only outstanding operations after a committed routing save", async () => {
  const replies = {};
  const { model, root, calls } = await render({}, replies);
  change(control(root, "Enable routing"), false);
  const field = ["TORRENT_CLIENTS", "films", "qbit_url"];
  const pending = {
    pendingChanges: new Map([
      [field.join("/"), { path: field, value: "https://new.invalid" }],
    ]),
    pendingRenamedTorrentClients: new Map([["direct", "films"]]),
    pendingTorrentClients: new Map([["direct", "qbittorrent"]]),
    pendingRemovedTorrentClients: new Set(["first", "second"]),
    pendingRemovedTrackers: new Set(["FICT"]),
    sections: [],
    API_BASE: "/api",
    setPendingChanges: (v) => (pending.pendingChanges = v),
    setPendingRenamedTorrentClients: (v) =>
      (pending.pendingRenamedTorrentClients = v),
    setPendingTorrentClients: (v) => (pending.pendingTorrentClients = v),
    setPendingRemovedTorrentClients: (v) =>
      (pending.pendingRemovedTorrentClients = v),
    setPendingRemovedTrackers: (v) => (pending.pendingRemovedTrackers = v),
    setStatusWithClear: (message) => messages.push(message),
    loadConfigOptions: async (_, remaining) => reloads.push(remaining),
    apiFetch: async (url, { body }) => {
      assert.equal(url, "/api/config_remove_subsection");
      assert.equal(pending.pendingChanges.size, 0);
      assert.equal(pending.pendingRenamedTorrentClients.size, 0);
      assert.equal(pending.pendingTorrentClients.size, 0);
      removed.push(JSON.parse(body).path.at(-1));
      return Response.json({
        success: removed.length !== 2,
        error: "removal failed",
      });
    },
  };
  const messages = [],
    removed = [],
    reloads = [];
  replies.load = Response.json({
    ...settings,
    enabled: false,
    named: ["films", "direct"],
    instances: { films: settings.instances.direct },
  });
  await act(async () => callbacks(model(), pending).save());
  assert.equal(messages.at(-1), "removal failed");
  assert.deepEqual(removed, ["first", "second"]);
  assert.deepEqual([...pending.pendingRemovedTorrentClients], ["second"]);
  assert.deepEqual([...reloads[0].TORRENT_CLIENTS], ["second"]);
  assert.deepEqual([...reloads[0].TRACKERS], ["FICT"]);
  assert.equal(model().dirty, false);
  assert.deepEqual(model().instances.films, settings.instances.direct);
  delete replies.load;
  change(control(root, "Enable routing"), true);
  await act(async () => callbacks(model(), pending).save());
  const saves = calls.filter((entry) => entry.action === "save");
  assert.equal(saves.length, 2);
  assert.equal(saves[1].renames, undefined);
  assert.equal(saves[1].additions, undefined);
  assert.equal(saves[1].updates, undefined);
  assert.deepEqual(removed, ["first", "second", "second", "FICT"]);
  assert.equal(messages.at(-1), "Saved");
});

test("saving a new client reloads only local settings without discovery", async () => {
  const replies = {};
  const { root, model, calls } = await render({}, replies);
  replies.load = Response.json({ ...settings, named: ["direct", "added"] });
  const updates = [];
  const page = callbacks(model(), {
    pendingTorrentClients: new Map([["added", "qbit"]]),
    API_BASE: "/api",
    loadConfigOptions: async () => {},
    apiFetch: async (url) => {
      updates.push(url);
      return Response.json({ success: true });
    },
  });
  await act(async () => page.save());
  assert.deepEqual(updates, ["/api/config_update"]);
  assert.deepEqual(
    calls.map((c) => c.action),
    ["load", "load"],
  );
  assert.match(text(root), /added/);
});

test("discovery keeps IDs through a rename and explicitly retires missing Qui cards", async () => {
  const { root, calls, model } = await render({
    instances: { ...settings.instances, "qui:3": { types: {} } },
  });
  assert.equal(
    root.findAllByType("button").filter((n) => text(n) === "Remove card")
      .length,
    1,
  );
  await click(root, "Refresh instances");
  assert.match(text(root), /Removed or unauthorized/);
  const card = root
    .findAllByType("section")
    .find((n) => text(n).startsWith("Movies qui:1"));
  assert.equal(control(card, "Movies").props.checked, true);
  const added = root
    .findAllByType("section")
    .find((n) => text(n).startsWith("Remote qui:2"));
  assert.equal(control(added, "Movies").props.checked, false);
  await click(root, "Remove card");
  await act(async () => model().save());
  assert.deepEqual(calls.at(-1).instances, settings.instances);
});
test("rename and fields share one operation ID across retries without routing edits", async () => {
  const replies = {};
  const { root, model, calls } = await render({}, replies);
  replies.load = Response.json({
    ...settings,
    instances: { renamed: settings.instances.direct },
    named: ["renamed"],
  });
  const updates = [];
  const messages = [];
  const pending = {
    pendingRenamedTorrentClients: new Map([["direct", "renamed"]]),
    pendingChanges: new Map([
      ["DEFAULT/screens", { path: ["DEFAULT", "screens"], value: 1 }],
    ]),
    sections: [],
    API_BASE: "/api",
    setStatusWithClear: (m) => messages.push(m),
    loadConfigOptions: async () => {},
    apiFetch: async (url, { body }) => {
      updates.push({ url, ...JSON.parse(body) });
      if (updates.length === 1) throw new Error("mock response lost");
      return Response.json({ success: true });
    },
  };
  await act(async () => callbacks(model(), pending).save());
  assert.equal(messages.at(-1), "mock response lost");
  assert.equal(updates.length, 1);
  assert.equal(updates[0].url, "/api/config_update");
  assert.match(updates[0].operation_id, /^[a-f0-9]{32}$/);
  assert.deepEqual(updates[0].renames, [
    { old_name: "direct", new_name: "renamed" },
  ]);
  assert.equal(updates[0].updates[0].value, 1);
  replies.load = Response.json({
    ...settings,
    instances: { renamed: settings.instances.direct },
    named: ["renamed"],
  });
  await act(async () => callbacks(model(), pending).save());
  assert.deepEqual(updates[0], updates[1]);
  assert.deepEqual(
    calls.map((c) => c.action),
    ["load", "load", "load"],
  );
  assert.equal(messages.at(-1), "Saved");
  assert.match(text(root), /renamed/);
  assert.doesNotMatch(text(root), /direct Named client/);
});

test("pending tracker exclusions follow client renames in the save batch", async () => {
  const { model } = await render();
  const pending = [
    { path: ["TRACKERS", "ONE", "client_to_skip"], value: "direct" },
    {
      path: ["TRACKERS", "TWO", "client_to_skip"],
      value: '["other","direct","qui:7"]',
    },
    { path: ["TRACKERS", "ONE", "label"], value: "direct" },
  ];
  let updates;
  const page = callbacks(model(), {
    pendingRenamedTorrentClients: new Map([["direct", "films"]]),
    pendingChanges: new Map(pending.map((item) => [item.path.join("/"), item])),
    sections: [],
    API_BASE: "/api",
    loadConfigOptions: async () => {},
    apiFetch: async (url, { body }) => {
      if (url === "/api/config_update") updates = JSON.parse(body).updates;
      return Response.json({ success: true });
    },
  });
  await act(async () => page.save());
  assert.deepEqual(
    updates.map((item) => item.value),
    ["films", ["other", "films", "qui:7"], "direct"],
  );
  assert.equal(pending[0].value, "direct");
});

test("a failed discovery cannot carry a typed key to a new CA", async () => {
  const { root, calls } = await render(
    {},
    {
      discover: Response.json({ success: false, error: "offline" }),
    },
  );
  change(control(root, "Native API key"), "mock");
  await click(root, "Refresh instances");
  change(control(root, "CA certificate file"), "/new.pem");
  assert.equal(control(root, "Native API key").props.value, "");
  await click(root, "Refresh instances");
  assert.equal(calls.length, 2);
});

test("Anime is optional and explains precedence when selected", async () => {
  const { root } = await render();
  const direct = root
    .findAllByType("section")
    .find((n) => text(n).startsWith("direct"));
  assert.doesNotMatch(text(root), /Unassigned \u00b7 Anime/);
  change(control(direct, "Anime"), true);
  assert.match(text(root), /Anime.*Movies.*TV/);
  assert.match(text(root), /Radarr.*Sonarr/);
  change(control(direct, "Anime"), false);
  assert.doesNotMatch(text(root), /Radarr.*Sonarr/);
});

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const babel = require("../web_ui/static/js/node_modules/@babel/core");

const read = (name) =>
  fs.readFileSync(path.join(__dirname, "../web_ui/static/js", name), "utf8");

const context = vm.createContext({ window: {} });
vm.runInContext(read("config_search.js"), context);
const { createEntry, search } = context.window.UAConfigSearch;

const find = (entries, query) =>
  Array.from(search(entries, query), (entry) => entry.id);
const field = (key, label, extra = {}) =>
  createEntry({ id: key, key, label, target: {}, ...extra });

const fields = [
  field("linking", "Linking", { breadcrumb: ["Torrent Clients"] }),
  field("screens", "Screens", { help: "Number of screenshots to capture." }),
  field("img_host_1", "Image Host 1", { breadcrumb: ["Image Hosting"] }),
  field("add_bluray_link", "Add Blu-ray Link"),
  field("write_log", "Write Log", { help: "Save the flow to a tmp folder." }),
  field("metadata_cache_dir", "Metadata Cache Directory"),
  field("multiScreens", "Multiple Screenshots"),
];

test("settings are found by key, label, keyword, synonym and help", () => {
  assert.deepEqual(find(fields, "img_host_1"), ["img_host_1"]);
  assert.equal(find(fields, "multi screens")[0], "multiScreens");
  assert.deepEqual(find(fields, "HARDLINK"), ["linking"]);
  assert.deepEqual(find(fields, "number of"), ["screens"]);
  assert.ok(find(fields, "screenshot").includes("screens"));
  for (const query of ["bluray", "blu-ray", "Blu ray"])
    assert.deepEqual(find(fields, query), ["add_bluray_link"]);
});

test("a synonym in a name ranks above a word in the help text", () => {
  assert.deepEqual(find(fields, "folder"), ["metadata_cache_dir", "write_log"]);
});

test("every word must match and blank queries return nothing", () => {
  assert.deepEqual(find(fields, "image nonexistent"), []);
  assert.deepEqual(find(fields, "  "), []);
  assert.deepEqual(find(fields, "--"), []);
});

test("scoped settings need the tracker's name", () => {
  const entries = [
    field("custom_signature", "Custom Signature"),
    createEntry({
      id: "tracker",
      key: "custom_signature",
      label: "Custom Signature",
      breadcrumb: ["Configured Trackers", "Aither"],
      scope: "Aither AITHER",
      target: {},
    }),
  ];
  assert.deepEqual(find(entries, "signature"), ["custom_signature"]);
  assert.deepEqual(find(entries, "aither signature"), ["tracker"]);
});

test("the page index covers its settings and leaves values out", () => {
  // Evaluate the page's own index builder, without mounting the application.
  const { code } = babel.transformSync(
    read("config_app.js").replace(/\(function mountConfigApp[\s\S]*$/, "") +
      "\nwindow.buildEntries = buildConfigSearchEntries;",
    {
      babelrc: false,
      configFile: false,
      // The page loads JSX through Babel in the browser; stub it here.
      parserOpts: { plugins: ["jsx"] },
      plugins: [
        ({ types: t }) => ({
          visitor: {
            JSXElement: (node) => node.replaceWith(t.nullLiteral()),
            JSXFragment: (node) => node.replaceWith(t.nullLiteral()),
          },
        }),
      ],
    },
  );
  const window = {
    UAConfigSearch: context.window.UAConfigSearch,
    UAApiKeyExpiry: {},
    location: { origin: "http://localhost" },
  };
  const page = vm.createContext({
    window,
    React: { Component: class {}, createContext: () => ({}) },
    document: { documentElement: {} },
    navigator: {},
    localStorage: { getItem: () => null },
    console,
  });
  vm.runInContext(code, page);

  const secret = "example-secret-value";
  const item = (key, extra = {}) => ({
    key,
    value: secret,
    example_value: secret,
    source: "config",
    help: [],
    ...extra,
  });
  const heading = (key, children) => ({ key, subsection: true, children });
  const entries = Array.from(
    window.buildEntries(
      [
        {
          section: "DEFAULT",
          items: [
            heading("CLIENT SELECTION", [item("default_torrent_client")]),
            heading("ARR INTEGRATION", [
              item("sonarr_url_1"),
              item("sonarr_url_2", { source: "example" }),
            ]),
            heading("METADATA CACHING", [
              {
                key: "metadata_cache_services",
                children: [
                  {
                    key: "tmdb",
                    children: [item("ttl_hours"), item("localized_ttl_hours")],
                  },
                ],
              },
            ]),
            heading("TRACKER CHECKS AND UPLOAD", [
              item("slot_rules"),
              item("upload_order"),
            ]),
          ],
        },
        {
          section: "TRACKERS",
          items: [
            item("default_trackers"),
            { key: "AITHER", source: "config", children: [item("api_key")] },
            {
              key: "MTEAM",
              source: "config",
              children: [item("custom_signature")],
            },
            { key: "BLUTOPIA", source: "example", children: [item("api_key")] },
          ],
        },
        {
          section: "TORRENT_CLIENTS",
          items: [
            { key: "seedbox", children: [item("qbit_url")] },
            { key: "unused", children: [item("qbit_url")] },
          ],
        },
        {
          section: "USENET",
          items: [heading("GENERAL SETTINGS", [item("host")])],
        },
      ],
      ["seedbox"],
      {
        trackers: [
          { name: "AITHER", display_name: "Aither", configured: true },
          { name: "MTEAM", display_name: "M-Team", configured: true },
          { name: "BLUTOPIA", display_name: "Blutopia", configured: false },
        ],
      },
    ),
  );
  const byId = new Map(entries.map((entry) => [entry.id, entry]));
  const ids = [...byId.keys()].filter((id) => !id.startsWith("page:"));
  assert.deepEqual(ids.sort(), [
    "DEFAULT/default_torrent_client",
    "DEFAULT/metadata_cache_services",
    "DEFAULT/metadata_cache_services/tmdb/localized_ttl_hours",
    "DEFAULT/metadata_cache_services/tmdb/ttl_hours",
    "DEFAULT/slot_rules",
    "DEFAULT/sonarr_url_1",
    "DEFAULT/upload_order",
    "TORRENT_CLIENTS/seedbox/qbit_url",
    "TRACKERS/AITHER",
    "TRACKERS/AITHER/api_key",
    "TRACKERS/BLUTOPIA",
    "TRACKERS/MTEAM",
    "TRACKERS/MTEAM/custom_signature",
    "USENET/host",
  ]);
  assert.equal(byId.size, entries.length);
  assert.equal(
    byId.get("DEFAULT/default_torrent_client").target.tab,
    "torrent_clients",
  );
  assert.equal(
    byId.get("DEFAULT/upload_order").breadcrumb.join(" > "),
    "Upload Workflow > Upload Behaviour",
  );
  assert.equal(byId.get("TRACKERS/BLUTOPIA").target.subTab, "available");
  assert.equal(find(entries, "2fa")[0], "page:security/");
  for (const query of ["MTEAM signature", "M-Team signature"])
    assert.deepEqual(find(entries, query), ["TRACKERS/MTEAM/custom_signature"]);
  const cacheField = "DEFAULT/metadata_cache_services/tmdb/localized_ttl_hours";
  assert.deepEqual(find(entries, "localized"), [cacheField]);
  assert.deepEqual(find(entries, "lifetime hours"), [cacheField]);
  assert.equal(find(entries, "tmdb lifetime hours").length, 2);
  assert.equal(
    byId.get(cacheField).target.expand,
    "DEFAULT/metadata_cache_services",
  );
  assert.ok(find(entries, "qbittorrent").includes("page:torrent_clients/"));
  assert.ok(!JSON.stringify(entries).includes(secret));
});

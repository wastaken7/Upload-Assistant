// Loaded alongside config_app.js with the same JSX transform.
(() => {
  const { useEffect, useState } = React;
  const labels = {
    MOVIE: "Movies",
    TV: "TV shows",
    ANIME: "Anime",
    FANRES: "Fan restorations",
    BOOK: "Books & audiobooks",
    GAME: "Games",
    MUSIC: "Music",
    SPORTS: "Sports",
    XXX: "Adult",
  };
  const button =
    "ua-config-save-button rounded-md px-3 py-2 text-xs font-semibold disabled:opacity-50";
  const field = "mt-1 block w-full rounded-md border p-2 text-sm";
  const input = "ua-config-input " + field;
  const select = "ua-config-select " + field;
  const description = "ua-config-service-description text-xs";
  const grid = "grid grid-cols-1 gap-3 sm:grid-cols-2";
  const summary = "cursor-pointer text-xs font-semibold";
  const paths = ["local_path", "remote_path", "linked_folder"];
  const native = (id) => id.startsWith("qui:");
  const urlOf = (settings) => settings.url.trim().replace(/\/+$/, "");

  // Preserve incomplete lines while editing. Normalize only at the API boundary.
  function options(values) {
    const result = { ...values };
    for (const key of [...paths, "super_seed_trackers"]) {
      const raw = result[key];
      if (raw === undefined || (Array.isArray(raw) && !raw.length)) continue;
      const entries = Array.isArray(raw)
        ? raw
        : raw.split(key === "super_seed_trackers" ? "," : "\n");
      result[key] = entries.map((v) => v.trim()).filter(Boolean);
      if (!result[key].length) delete result[key];
    }
    if (result.priority !== undefined) {
      const value = Number(result.priority);
      if (!Number.isSafeInteger(value))
        throw new Error("Priority must be a whole number.");
      result.priority = value;
    }
    if ((result.local_path?.length || 0) !== (result.remote_path?.length || 0))
      throw new Error("Pair each Upload Assistant root with a client root.");
    return result;
  }

  function serialize(instances) {
    return Object.fromEntries(
      Object.entries(instances).map(([id, card]) => {
        const types = Object.fromEntries(
          Object.entries(card.types).map(([type, rule]) => [
            type,
            options(rule),
          ]),
        );
        return [
          id,
          { types, ...(card.defaults && { defaults: options(card.defaults) }) },
        ];
      }),
    );
  }

  // Owned by the settings page so tab changes retain edits in memory only.
  window.useRoutingSettings = function useRoutingSettings(
    apiFetch,
    base,
    renamed,
    removed,
  ) {
    const [saved, setSaved] = useState(null);
    const [edits, setEdits] = useState(null);
    const [found, setFound] = useState(null);
    const [busy, setBusy] = useState(false);
    const [message, setMessage] = useState("");
    const refreshOnDiscard = React.useRef(false);
    const draft = edits || saved;

    async function request(action, body = {}) {
      const response = await apiFetch(
        base + (action === "save" ? "/config_routing_save" : "/config_routing"),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, ...body }),
        },
      );
      const data = await window.UAConfigSave.readResponse(response);
      if (!response.ok || !data?.success)
        throw new Error(data?.error || "Routing request failed.");
      return data;
    }
    function discard() {
      if (refreshOnDiscard.current) {
        setSaved(null);
        refreshOnDiscard.current = false;
      }
      setEdits(null);
      setFound(null);
      setMessage("");
    }
    function invalidate(keepDraft = false) {
      // A structural write may have completed even if its response was lost.
      // Keep the draft and its credential baseline available until discard.
      refreshOnDiscard.current = true;
      if (!keepDraft) discard();
    }
    async function load() {
      setBusy(true);
      setMessage("");
      try {
        setSaved(await request("load"));
      } catch (error) {
        setMessage(error.message);
      } finally {
        setBusy(false);
      }
    }
    function update(patch) {
      setEdits({ ...draft, ...patch });
      setMessage("");
    }
    const url = draft ? urlOf(draft) : "";
    const ca_file = draft?.ca_file?.trim() || "";
    const changed =
      Boolean(saved) &&
      (url !== urlOf(saved) || ca_file !== (saved.ca_file || "").trim());
    const newServer =
      Boolean(saved) && url !== (draft.connectedUrl ?? urlOf(saved));
    const hasKey = saved?.has_key && !changed;
    const instances = Object.fromEntries(
      Object.entries(draft?.instances || {}).filter(
        ([id]) => !native(id) || !newServer,
      ),
    );
    const pendingRemoval = (id) => removed.has(renamed.get(id) || id);
    function connection() {
      if (url && !hasKey && !draft.api_key?.trim())
        throw new Error("Enter a native API key for this Qui connection.");
      return {
        url,
        api_key: url ? draft.api_key || "" : "",
        ca_file: url ? ca_file : "",
      };
    }
    async function save(
      updates = [],
      pendingRenames = new Map(),
      pendingAdditions = new Map(),
    ) {
      if (!edits) return;
      if (url && newServer)
        throw new Error("Refresh instances before saving a new Qui server.");
      const values = {
        enabled: draft.enabled,
        instances: serialize(instances),
      };
      // Send the draft under the saved names. The server handles card removal,
      // rename conflicts and field updates in the same transaction.
      const renames = Array.from(pendingRenames, ([old_name, new_name]) => ({
        old_name,
        new_name,
      }));
      const additions = Array.from(pendingAdditions, ([name, template]) => ({
        name,
        template,
      }));
      const data = await request("save", {
        ...connection(),
        ...values,
        ...(renames.length && { renames }),
        ...(additions.length && { additions }),
        ...(updates.length && { updates }),
      });
      setSaved({
        ...values,
        url,
        ca_file: url ? ca_file : "",
        has_key: data.has_key,
        named: draft.named,
        types: draft.types,
      });
      setEdits(null);
      setMessage("Routing settings saved.");
    }
    return {
      draft,
      dirty: Boolean(edits),
      busy,
      message,
      found,
      hasKey,
      newServer,
      url,
      instances,
      renamed,
      pendingRemoval,
      blockedRemoval: Object.keys(instances).find(pendingRemoval),
      update,
      discard,
      invalidate,
      save,
      load,
      editConnection(patch) {
        const differentTarget =
          (patch.url !== undefined && urlOf(patch) !== url) ||
          (patch.ca_file !== undefined && patch.ca_file.trim() !== ca_file);
        if (differentTarget || "api_key" in patch) setFound(null);
        update(differentTarget ? { ...patch, api_key: "" } : patch);
      },
      async run(action, sample, describe) {
        setBusy(true);
        setMessage("");
        try {
          if (action === "discover") {
            const data = await request(action, connection());
            // Qui IDs are local to a server. Never transfer assignments across servers.
            if (newServer) update({ connectedUrl: url, instances });
            setFound(data);
            setMessage(
              "Qui " +
                data.version +
                " · " +
                Object.keys(data.instances).length +
                " authorized instances",
            );
          } else {
            const data = await request("preview", {
              instances: serialize(instances),
              sample,
            });
            setMessage(describe(data));
          }
        } catch (error) {
          if (action === "discover") setFound(null);
          setMessage(error.message);
        } finally {
          setBusy(false);
        }
      },
    };
  };

  function Coverage({ types, instances }) {
    const missing = [],
      overlap = [];
    for (const type of types) {
      const rules = Object.values(instances)
        .map((card) => card.types[type])
        .filter(Boolean);
      const priorities = rules.map((rule) => Number(rule.priority ?? 0));
      if (!rules.length && type !== "ANIME") missing.push(labels[type] || type);
      else if (new Set(priorities).size < rules.length)
        overlap.push(labels[type] || type);
    }
    return (
      <div className={description} role="status">
        {Object.values(instances).some((card) => card.types.ANIME) && (
          <p>
            Matching Anime rules override both Movies and TV. If Radarr handles
            all movies and Sonarr handles all series, leave Anime unchecked or
            limit it to your anime series folder in Advanced.
          </p>
        )}
        {overlap.length > 0 && (
          <p className="font-semibold">
            Overlap · {overlap.join(", ")}. If multiple rules match at the same
            top priority, injection pauses. Set distinct priorities or narrow
            the filters in Advanced.
          </p>
        )}
        {missing.length > 0 && <p>Unassigned · {missing.join(", ")}</p>}
      </div>
    );
  }

  function Fields({ values, change, type, named }) {
    const [open, setOpen] = useState(false);
    function textField(key, label) {
      const multiline = paths.includes(key);
      const Tag = multiline ? "textarea" : "input";
      const value = values[key] ?? "";
      const priority = key === "priority";
      const allowEmpty = [
        "qbit_cat",
        "qbit_tag",
        "qbit_cross_cat",
        "qbit_cross_tag",
      ].includes(key);
      const field = (
        <label className="text-xs">
          {label}
          <Tag
            className={input}
            rows={multiline ? 2 : undefined}
            type={multiline ? undefined : priority ? "number" : "text"}
            step={priority ? 1 : undefined}
            placeholder={
              multiline
                ? "One per line, in matching order"
                : priority
                  ? "0 · higher wins"
                  : allowEmpty && values[key] !== undefined
                    ? "None"
                    : "Inherit"
            }
            value={
              Array.isArray(value) ? value.join(multiline ? "\n" : ", ") : value
            }
            onChange={(e) =>
              change(
                key,
                allowEmpty ? e.target.value : e.target.value || undefined,
              )
            }
          />
        </label>
      );
      if (!allowEmpty) return field;
      return (
        <div className="text-xs">
          {field}
          <button
            type="button"
            className="underline"
            onClick={() =>
              change(key, values[key] === undefined ? "" : undefined)
            }
          >
            {values[key] === undefined ? "Clear" : "Inherit"}
          </button>
        </div>
      );
    }
    function choice(key, label, choices, inherit = true) {
      let selected = values[key];
      if (key === "match_existing_content" && selected !== undefined) {
        selected = selected === true ? "prefer" : selected || "off";
      }
      return (
        <label className="text-xs">
          {label}
          <select
            className={select}
            value={String(selected ?? (inherit ? "" : false))}
            onChange={(e) => {
              const value = e.target.value;
              change(
                key,
                value === "true" || value === "false"
                  ? value === "true"
                  : value || undefined,
              );
            }}
          >
            {inherit && <option value="">Inherit</option>}
            {Object.entries(choices).map(([value, title]) => (
              <option key={value} value={value}>
                {title}
              </option>
            ))}
          </select>
        </label>
      );
    }
    return (
      <details
        className="ua-config-admin-divider border-t py-2"
        onToggle={(e) => setOpen(e.currentTarget.open)}
      >
        <summary className={summary}>
          {type ? (labels[type] || type) + " overrides" : "Instance defaults"}
        </summary>
        {open && (
          <div className="mt-3 space-y-3">
            <div className={grid}>
              {textField("qbit_tag", "Tags")}
              {textField("qbit_cat", "Category")}
              {textField("local_path", "Upload Assistant roots")}
              {textField("remote_path", "Client roots")}
              {choice("linking", "Link method", {
                none: "Seed in place",
                hardlink: "Hardlink",
                symlink: "Symlink",
              })}
              {textField("linked_folder", "Link directories")}
            </div>
            <div className={grid}>
              {choice("cross_seed", "Cross-seeding", {
                true: "Allow",
                false: "Disable",
              })}
              {values.cross_seed !== false &&
                choice(
                  "start_cross_seeds",
                  "Start verified cross-seeds",
                  { true: "Yes", false: "No" },
                  Boolean(type),
                )}
            </div>
            {values.cross_seed !== false && (
              <div className={grid}>
                {textField("qbit_cross_tag", "Cross-seed tags")}
                {textField("qbit_cross_cat", "Cross-seed category")}
              </div>
            )}
            <details>
              <summary className={summary}>Advanced</summary>
              <div className={grid + " mt-3"}>
                {type && textField("priority", "Priority")}
                {type && textField("path", "Source path prefix")}
                {type && textField("tracker", "Tracker")}
                {type && textField("source_tag", "Required source tag")}
                {type &&
                  textField("source_category", "Required source category")}
                {choice("use_tracker_as_tag", "Use tracker as tag", {
                  true: "Yes",
                  false: "No",
                })}
                {choice("content_layout", "Content layout", {
                  Original: "Original",
                  NoSubfolder: "No subfolder",
                })}
                {choice("match_existing_content", "Match existing content", {
                  off: "Off",
                  prefer: "Prefer",
                  require: "Require",
                })}
                {named &&
                  textField(
                    "super_seed_trackers",
                    "Super-seed trackers (comma-separated)",
                  )}
              </div>
            </details>
          </div>
        )}
      </details>
    );
  }

  function Card({ id, title, status, card, types, onChange, missing }) {
    const assigned = card.types;
    const update = (type, key, value) => {
      const values = { ...(type ? assigned[type] : card.defaults) };
      if (value === undefined) delete values[key];
      else values[key] = value;
      onChange(
        type
          ? { ...card, types: { ...assigned, [type]: values } }
          : { ...card, defaults: values },
      );
    };
    return (
      <section className="ua-config-client-settings-group rounded-lg border p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">
            {title}{" "}
            {native(id) && title !== id && (
              <small className="font-normal">{id}</small>
            )}
          </h3>
          <span className={description}>
            {status} · {Object.keys(assigned).length || "Unassigned"}
          </span>
          {missing && (
            <button
              className="ua-config-danger-button rounded-md border px-2 py-1 text-xs"
              type="button"
              onClick={() => onChange(null)}
            >
              Remove card
            </button>
          )}
        </div>
        <div className="my-3 flex flex-wrap gap-2">
          {types.map((type) => (
            <label
              key={type}
              className={
                (assigned[type] ? "ua-config-list-tag" : "ua-config-input") +
                " flex cursor-pointer items-center gap-2 rounded-md border px-2 py-1 text-xs"
              }
            >
              <input
                type="checkbox"
                checked={Boolean(assigned[type])}
                onChange={(e) => {
                  const next = { ...assigned };
                  if (e.target.checked) next[type] = {};
                  else delete next[type];
                  onChange({ ...card, types: next });
                }}
              />
              {labels[type] || type}
            </label>
          ))}
        </div>
        {[null, ...Object.keys(assigned)].map((type) => (
          <Fields
            key={type || "defaults"}
            values={type ? assigned[type] : card.defaults || {}}
            change={(key, value) => update(type, key, value)}
            type={type}
            named={!native(id)}
          />
        ))}
      </section>
    );
  }

  window.UARouting = function Routing({ routing, saving }) {
    const {
      draft,
      dirty,
      busy,
      message,
      found,
      hasKey,
      newServer,
      url,
      instances,
      renamed,
      pendingRemoval,
      load,
      update,
      editConnection,
      run,
    } = routing;
    const [sample, setSample] = useState({ media: "MOVIE" });
    useEffect(() => {
      if (!draft && !busy && !message) load();
    }, [draft, busy, message]);
    if (!draft)
      return (
        <div role="status">
          {message || "Loading routing settings…"}{" "}
          {message && (
            <button className={button} type="button" onClick={load}>
              Retry
            </button>
          )}
        </div>
      );
    if (draft.invalid)
      return (
        <div className="ua-config-section space-y-3 rounded-xl border p-4">
          <h2 className="text-sm font-semibold">Automatic torrent routing</h2>
          <p role="alert">
            Invalid routing settings. Reset to disable routing and clear all
            assignments and the saved key. Use Save Config to confirm.
          </p>
          <button
            type="button"
            className="ua-config-danger-button rounded-md border px-3 py-2 text-xs"
            disabled={saving}
            onClick={() =>
              update({
                invalid: false,
                enabled: false,
                instances: {},
                url: "",
                ca_file: "",
                has_key: false,
              })
            }
          >
            Reset routing
          </button>
        </div>
      );
    const ids = [
      ...new Set([
        ...Object.keys(found?.instances || {}),
        ...Object.keys(instances),
        ...draft.named.filter((id) => !pendingRemoval(id)),
      ]),
    ];
    function status(id) {
      if (pendingRemoval(id)) return "Pending removal";
      if (!native(id))
        return draft.named.includes(id) ? "Named client" : "Missing";
      if (!url) return "No Qui server";
      if (!found) return "Refresh to check";
      if (!found.instances[id]) return "Removed or unauthorized";
      return found.instances[id].online ? "Online" : "Offline";
    }
    const title = (id) => found?.instances[id]?.name || renamed.get(id) || id;
    const describe = (data) =>
      [
        labels[data.media] || data.media,
        title(data.client),
        status(data.client),
        data.placement,
        data.path,
        data.category && "Category " + data.category,
        data.tags && "Tags " + data.tags,
        data.start_cross_seeds !== undefined &&
          (data.start_cross_seeds
            ? "Start after verification"
            : "Keep stopped"),
      ]
        .filter(Boolean)
        .join(" · ");
    return (
      <section className="ua-config-section overflow-hidden rounded-xl border">
        <div className="ua-config-section-heading flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
          <h2 className="text-sm font-semibold">Automatic torrent routing</h2>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              disabled={busy || saving}
              checked={draft.enabled}
              onChange={(e) => update({ enabled: e.target.checked })}
            />
            Enable routing
          </label>
        </div>
        <fieldset
          disabled={busy || saving}
          className="ua-config-section-panel min-w-0 space-y-3 p-4"
        >
          <p className={description}>
            Connect Qui with Instances read and Torrents write, or assign a
            saved qBittorrent client below. Manual client choices take priority.
          </p>
          <div className={grid}>
            <label className="text-xs">
              Qui server URL
              <input
                type="url"
                className={input}
                value={draft.url}
                placeholder="https://qui.example.com"
                onChange={(e) => editConnection({ url: e.target.value })}
              />
            </label>
            <label className="text-xs">
              Native API key
              <input
                className={input}
                type="password"
                autoComplete="new-password"
                value={draft.api_key || ""}
                placeholder={
                  hasKey ? "Saved · leave blank to keep" : "Enter a native key"
                }
                onChange={(e) => editConnection({ api_key: e.target.value })}
              />
            </label>
          </div>
          <details>
            <summary className={summary}>Advanced connection settings</summary>
            <label className="text-xs">
              CA certificate file
              <input
                className={input}
                placeholder="Absolute path on the Upload Assistant server"
                value={draft.ca_file || ""}
                onChange={(e) => editConnection({ ca_file: e.target.value })}
              />
            </label>
          </details>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              className={button}
              disabled={!url}
              onClick={() => run("discover")}
            >
              Refresh instances
            </button>
            {newServer && (
              <p className={description}>
                {url
                  ? "Refresh to connect this server. Its instances will start unassigned."
                  : "Saving will remove the Qui key and all native assignments."}
              </p>
            )}
          </div>
          <Coverage types={draft.types} instances={instances} />
          <div className="grid items-start gap-3 xl:grid-cols-2">
            {ids.map((id) => (
              <Card
                key={id}
                id={id}
                title={title(id)}
                status={status(id)}
                missing={
                  native(id)
                    ? found
                      ? !found.instances[id]
                      : !url || !Object.keys(instances[id]?.types || {}).length
                    : pendingRemoval(id) || !draft.named.includes(id)
                }
                types={draft.types}
                card={
                  Object.hasOwn(instances, id) ? instances[id] : { types: {} }
                }
                onChange={(card) => {
                  const next = Object.assign(
                    Object.create(null),
                    draft.instances,
                  );
                  if (
                    card &&
                    (Object.keys(card.types).length ||
                      Object.keys(card.defaults || {}).length)
                  )
                    next[id] = card;
                  else delete next[id];
                  update({ instances: next });
                }}
              />
            ))}
          </div>
          <details className="ua-config-admin-divider rounded-lg border p-3">
            <summary className={summary}>Preview a route</summary>
            <p className={description + " my-2"}>
              Preview uses sample metadata. Automatic uploads check ownership
              before posting and again at injection.
            </p>
            <div className={grid + " mb-3"}>
              <label className="text-xs">
                Media
                <select
                  className={select}
                  value={sample.media}
                  onChange={(e) =>
                    setSample({ ...sample, media: e.target.value })
                  }
                >
                  {draft.types
                    .filter((type) => type !== "ANIME")
                    .map((type) => (
                      <option key={type} value={type}>
                        {labels[type] || type}
                      </option>
                    ))}
                </select>
              </label>
              <label className="text-xs">
                Payload owner
                <select
                  className={select}
                  value={sample.owner || ""}
                  onChange={(e) =>
                    setSample({ ...sample, owner: e.target.value })
                  }
                >
                  <option value="">Unknown</option>
                  {ids.map((id) => (
                    <option key={id} value={id}>
                      {title(id)}
                    </option>
                  ))}
                </select>
              </label>
              {Object.entries({
                path: "Source path",
                tracker: "Tracker",
                tags: "Source tags",
                category: "Source category",
              }).map(([key, label]) => (
                <label className="text-xs" key={key}>
                  {label}
                  <input
                    className={input}
                    value={sample[key] || ""}
                    onChange={(e) =>
                      setSample({ ...sample, [key]: e.target.value })
                    }
                  />
                </label>
              ))}
              {["anime", "cross"].map((key) => (
                <label key={key} className="flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={Boolean(sample[key])}
                    onChange={(e) =>
                      setSample({ ...sample, [key]: e.target.checked })
                    }
                  />
                  {key === "anime" ? "Anime" : "Cross-seed"}
                </label>
              ))}
            </div>
            <button
              type="button"
              className={button}
              onClick={() =>
                run(
                  "preview",
                  {
                    ...sample,
                    owner: ids.includes(sample.owner)
                      ? sample.owner
                      : undefined,
                  },
                  describe,
                )
              }
            >
              Preview route
            </button>
          </details>
          <p className="text-xs" role="status">
            {busy
              ? "Working…"
              : message ||
                (dirty
                  ? "Unsaved routing changes · Use Save Config to apply."
                  : "")}
          </p>
        </fieldset>
      </section>
    );
  };
})();

// Loaded alongside config_app.js with the same JSX transform.
(() => {
  const { useState, useEffect } = React;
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
    "ua-config-service-action rounded-md border px-3 py-2 text-xs font-semibold disabled:opacity-50";
  const input =
    "mt-1 block w-full rounded-md border bg-transparent p-2 text-sm";
  const blank = { types: {} };

  function Fields({ values, change, advanced = false }) {
    const fields = {
      qbit_tag: "Tags",
      qbit_cat: "Category",
      qbit_cross_tag: "Cross-seed tags",
      qbit_cross_cat: "Cross-seed category",
      local_path: "Upload Assistant roots",
      remote_path: "Client roots",
      linked_folder: "Link directories",
    };
    if (advanced)
      Object.assign(fields, {
        priority: "Priority",
        path: "Source path prefix",
        tracker: "Tracker",
        source_tag: "Required source tag",
        source_category: "Required source category",
      });
    return (
      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
        {Object.entries(fields).map(([key, label]) => {
          const paths = ["local_path", "remote_path", "linked_folder"].includes(
            key,
          );
          const Field = paths ? "textarea" : "input";
          const value = values[key] ?? "";
          return (
            <label key={key} className="text-xs">
              {label}
              <Field
                className={input}
                rows={paths ? 2 : undefined}
                type={key === "priority" ? "number" : "text"}
                value={Array.isArray(value) ? value.join("\n") : value}
                placeholder={
                  paths
                    ? "One per line, in matching order"
                    : key === "priority"
                      ? "0 · higher wins"
                      : advanced
                        ? "Inherit or leave blank"
                        : ""
                }
                onChange={(e) =>
                  change(
                    key,
                    e.target.value === ""
                      ? undefined
                      : paths
                        ? e.target.value.split("\n")
                        : key === "priority"
                          ? Number(e.target.value)
                          : e.target.value,
                  )
                }
              />
            </label>
          );
        })}
        <label className="text-xs">
          Link method
          <select
            className={input}
            value={values.linking || ""}
            onChange={(e) => change("linking", e.target.value || undefined)}
          >
            <option value="">Inherit</option>
            <option value="none">Seed in place</option>
            <option value="hardlink">Hardlink</option>
            <option value="symlink">Symlink</option>
          </select>
        </label>
        <label className="text-xs">
          Cross-seeding
          <select
            className={input}
            value={String(values.cross_seed ?? "")}
            onChange={(e) =>
              change(
                "cross_seed",
                e.target.value === "" ? undefined : e.target.value === "true",
              )
            }
          >
            <option value="">Inherit</option>
            <option value="true">Allow stopped adds</option>
            <option value="false">Disable</option>
          </select>
        </label>
      </div>
    );
  }

  function Card({ id, title, status, card, types, onChange }) {
    const assigned = card.types;
    const update = (type, key, value) => {
      const values = {
        ...(type ? assigned[type] : card.defaults),
        [key]: value,
      };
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
            {title !== id && <small className="font-normal">{id}</small>}
          </h3>
          <span className="text-xs">
            {status} · {Object.keys(assigned).length || "Unassigned"}
          </span>
        </div>
        <div className="my-3 flex flex-wrap gap-2">
          {types.map((type) => (
            <label
              className="flex cursor-pointer items-center gap-2 rounded-md border px-2 py-1 text-xs"
              key={type}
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
          <details key={type || "defaults"} className="border-t py-2">
            <summary className="cursor-pointer text-xs font-semibold">
              {type
                ? (labels[type] || type) + " overrides and rules"
                : "Instance defaults"}
            </summary>
            <Fields
              values={type ? assigned[type] : card.defaults || {}}
              change={(key, value) => update(type, key, value)}
              advanced={Boolean(type)}
            />
          </details>
        ))}
      </section>
    );
  }

  window.UARouting = function Routing({ apiFetch, base }) {
    const [draft, setDraft] = useState(null);
    const [found, setFound] = useState(null);
    const [server, setServer] = useState("");
    const [sample, setSample] = useState({ media: "MOVIE" });
    const [busy, setBusy] = useState(false);
    const [message, setMessage] = useState("");
    const [dirty, setDirty] = useState(false);

    const request = async (action, settings = {}) => {
      const response = await apiFetch(
        base + (action === "save" ? "/config_routing_save" : "/config_routing"),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...settings, action }),
        },
      );
      const data = await response.json();
      if (!data.success)
        throw new Error(data.error || "Routing request failed.");
      return data;
    };
    useEffect(() => {
      let active = true;
      (async () => {
        try {
          const settings = await request("load");
          if (!active) return;
          setDraft(settings);
          setServer(settings.url.replace(/\/+$/, ""));
          if (settings.url && settings.has_key && settings.enabled) {
            setBusy(true);
            const result = await request("discover", settings);
            if (active) setFound(result);
          }
        } catch (error) {
          if (active) setMessage(error.message);
        } finally {
          if (active) setBusy(false);
        }
      })();
      return () => {
        active = false;
      };
    }, []);
    if (!draft)
      return <p role="status">{message || "Loading routing settings…"}</p>;
    const update = (patch) => {
      setDraft({ ...draft, ...patch });
      setDirty(true);
      setMessage("");
    };
    const currentUrl = draft.url.trim().replace(/\/+$/, "");
    const serverChanged = currentUrl !== server;
    const ids = [
      ...new Set([
        ...Object.keys(found?.instances || {}),
        ...Object.keys(draft.instances),
        ...draft.named,
      ]),
    ];
    const status = (id) =>
      !id.startsWith("qui:")
        ? draft.named.includes(id)
          ? "Named client"
          : "Missing"
        : !found
          ? "Refresh to check"
          : !found.instances[id]
            ? "Removed or unauthorized"
            : found.instances[id].online
              ? "Online"
              : "Offline";
    const title = (id) => found?.instances[id]?.name || id;
    const act = async (action) => {
      setBusy(true);
      setMessage("");
      try {
        const data = await request(action, { ...draft, sample });
        if (action === "discover") {
          if (serverChanged) {
            // IDs are namespaced by server. Never carry assignments to a new server.
            const named = Object.fromEntries(
              Object.entries(draft.instances).filter(
                ([id]) => !id.startsWith("qui:"),
              ),
            );
            update({ instances: named });
            setServer(currentUrl);
          }
          setFound(data);
          setMessage(
            "Qui " +
              data.version +
              " · " +
              Object.keys(data.instances).length +
              " authorized instances",
          );
        } else if (action === "save") {
          setDirty(false);
          setDraft({ ...draft, api_key: "", has_key: data.has_key });
          setServer(currentUrl);
          setMessage("Routing settings saved.");
        } else {
          setMessage(
            [
              labels[data.media],
              title(data.client),
              status(data.client),
              data.path,
              data.category && "Category " + data.category,
              data.tags && "Tags " + data.tags,
            ]
              .filter(Boolean)
              .join(" · "),
          );
        }
      } catch (error) {
        if (action === "discover") setFound(null);
        setMessage(error.message);
      } finally {
        setBusy(false);
      }
    };
    return (
      <section className="ua-config-section overflow-hidden rounded-xl border">
        <div className="ua-config-section-heading flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
          <h2 className="text-sm font-semibold">Automatic torrent routing</h2>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              disabled={busy}
              checked={draft.enabled}
              onChange={(e) => update({ enabled: e.target.checked })}
            />
            Enable routing
          </label>
        </div>
        <fieldset
          disabled={busy}
          className="ua-config-section-panel space-y-4 p-4"
        >
          <p className="ua-config-service-description text-xs">
            Connect Qui once with Instances read and Torrents write. Assign
            media below. When enabled, unresolved routes hold injection. Manual
            client choices take priority.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs">
              Qui server URL
              <input
                type="url"
                className={input}
                value={draft.url}
                placeholder="https://qui.example.com"
                onChange={(e) => {
                  setFound(null);
                  update({ url: e.target.value, api_key: "" });
                }}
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
                  draft.has_key && !serverChanged
                    ? "Saved · leave blank to keep"
                    : "Enter a native key"
                }
                onChange={(e) => {
                  setFound(null);
                  update({ api_key: e.target.value });
                }}
              />
            </label>
          </div>
          <button
            type="button"
            className={button}
            disabled={!draft.url}
            onClick={() => act("discover")}
          >
            Refresh instances
          </button>
          {serverChanged && currentUrl && (
            <p className="text-xs" role="status">
              Refresh to connect this server. Its instances will start
              unassigned.
            </p>
          )}
          <div className="grid items-start gap-3 xl:grid-cols-2">
            {ids.map((id) => (
              <Card
                key={id}
                id={id}
                title={title(id)}
                status={status(id)}
                types={draft.types}
                card={draft.instances[id] || blank}
                onChange={(card) =>
                  update({ instances: { ...draft.instances, [id]: card } })
                }
              />
            ))}
          </div>
          <details className="rounded-lg border p-3">
            <summary className="cursor-pointer text-sm font-semibold">
              Preview a route
            </summary>
            <p className="ua-config-service-description my-2 text-xs">
              Simulate the rules with sample metadata. Files and ownership are
              checked again at injection.
            </p>
            <div className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="text-xs">
                Media
                <select
                  className={input}
                  value={sample.media}
                  onChange={(e) =>
                    setSample({ ...sample, media: e.target.value })
                  }
                >
                  {draft.types.map((type) => (
                    <option key={type} value={type}>
                      {labels[type]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-xs">
                Payload owner
                <select
                  className={input}
                  value={sample.owner || ""}
                  onChange={(e) =>
                    setSample({ ...sample, owner: e.target.value })
                  }
                >
                  <option value="">Unknown</option>
                  {ids.map((id) => (
                    <option key={id} value={id}>
                      {title(id)} ({id})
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
              onClick={() => act("preview")}
            >
              Preview route
            </button>
          </details>
          <div className="flex flex-wrap items-center gap-3">
            <button
              className={button}
              type="button"
              disabled={!dirty || (serverChanged && Boolean(currentUrl))}
              onClick={() => act("save")}
            >
              Save routing
            </button>
            <p className="text-xs" role="status">
              {busy
                ? "Working…"
                : message || (dirty ? "Unsaved routing changes" : "")}
            </p>
          </div>
        </fieldset>
      </section>
    );
  };
})();

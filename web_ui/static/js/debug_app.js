const { useEffect, useRef, useState } = React;
const APP_BASE = window.location.origin;
const LucideIcon = window.UALucideIcon;

const AssetIcon = ({ name, className = "h-5 w-5" }) => (
  <LucideIcon name={name} className={className} />
);

const apiFetch = (url, options = {}) =>
  window.uaApiFetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });

const NAV_LINKS = [
  ["upload", "Upload", "/"],
  ["config", "Config", "/config"],
  ["stats", "Stats", "/stats"],
  ["history", "History", "/history"],
  ["debug", "Debug", "/debug"],
];

// Debug tools shown as tabs; each entry renders one panel.
const DEBUG_TOOLS = [
  {
    id: "name-check",
    label: "Name check",
    description:
      "See how Upload Assistant reads a release name: title, year, group, season and episode, source and more. Nothing is uploaded and no files are read.",
  },
  {
    id: "upload-preview",
    label: "Upload preview",
    description:
      "Run a release through every step without uploading: per-tracker names, upload fields, duplicate checks and tracker rules. Screenshots, image hosting, torrent hashing and seeding are skipped, so it finishes quickly.",
  },
];

// A debug run never uploads; the rest skips the slow steps a preview does not need.
// --skip-screens skips capture but keeps the configured screenshot count, so
// tracker rules that require a minimum number of screenshots still pass.
const PREVIEW_ARGS = [
  "--debug",
  "--skip-screens",
  "--skip-imagehost-upload",
  "--no-seed",
  "--nohash",
];

// Quote an argument that contains spaces, the way the Upload page's argument box expects.
const quoteArg = (value) =>
  /\s/.test(value) ? `"${value.replace(/"/g, '\\"')}"` : value;

// The last value of a repeated flag wins, so the order sets precedence: a
// --trackers typed in the extra arguments overrides the tracker field, and the
// preview's fixed flags come last so extra arguments cannot undo them.
const buildPreviewArgs = (trackers, extraArgs) => {
  const trackerList = trackers
    .split(/[\s,]+/)
    .map((tracker) => tracker.trim().toUpperCase())
    .filter(Boolean);
  const trackerArgs = trackerList.length
    ? ["--trackers", trackerList.join(",")]
    : [];
  const extra = extraArgs.trim();
  return [
    ...trackerArgs.map(quoteArg),
    ...(extra ? [extra] : []),
    ...PREVIEW_ARGS.map(quoteArg),
  ].join(" ");
};

const UA_FIELDS = [
  ["category", "Category"],
  ["title", "Title"],
  ["alternative_title", "Alternative title"],
  ["year", "Year"],
  ["release_group", "Release group"],
];

const GUESSIT_LABELS = {
  type: "Type",
  title: "Title",
  alternative_title: "Alternative title",
  year: "Year",
  season: "Season",
  episode: "Episode",
  episode_title: "Episode title",
  date: "Date",
  screen_size: "Resolution",
  source: "Source",
  other: "Other",
  edition: "Edition",
  video_codec: "Video codec",
  color_depth: "Colour depth",
  audio_codec: "Audio codec",
  audio_channels: "Audio channels",
  streaming_service: "Streaming service",
  release_group: "Release group",
  container: "Container",
};

const formatValue = (value) => {
  if (value === null || value === undefined || value === "") return null;
  if (Array.isArray(value)) return value.join(", ");
  return String(value);
};

function WorkspaceNav({
  colorTheme,
  interfaceStyle,
  isDarkMode,
  onColorThemeChange,
  onInterfaceStyleChange,
  onToggleMode,
  onLogout,
}) {
  const [appearanceOpen, setAppearanceOpen] = useState(false);
  const appearanceRef = useRef(null);
  useEffect(() => {
    if (!appearanceOpen) return undefined;
    const closeWhenOutside = (event) => {
      if (!appearanceRef.current?.contains(event.target)) {
        setAppearanceOpen(false);
      }
    };
    const closeOnEscape = (event) => {
      if (event.key === "Escape") setAppearanceOpen(false);
    };
    document.addEventListener("pointerdown", closeWhenOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeWhenOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [appearanceOpen]);

  return (
    <>
      <aside
        className="ua-app-rail fixed inset-y-0 left-0 z-30 hidden w-20 flex-col border-r md:flex"
        aria-label="Application navigation"
      >
        <div className="ua-app-rail-brand flex h-20 shrink-0 flex-col items-center justify-center gap-1 border-b px-2">
          <img
            src={window.UA_LOGO_URL}
            alt="Upload Assistant"
            className="h-8 w-8"
          />
          <span className="text-[0.65rem] font-semibold opacity-60">
            {window.UA_APP_VERSION}
          </span>
        </div>
        <nav className="grid gap-1 p-2" aria-label="Workspaces">
          {NAV_LINKS.map(([id, label, href]) => (
            <a
              key={id}
              href={`${APP_BASE}${href}`}
              className="ua-app-rail-button rounded-lg"
              data-active={id === "debug" ? "true" : "false"}
              aria-current={id === "debug" ? "page" : undefined}
            >
              <AssetIcon name={id} />
              <span>{label}</span>
            </a>
          ))}
        </nav>
        <div className="min-h-4 flex-1"></div>
        <div className="ua-app-rail-footer grid shrink-0 gap-1 border-t p-2">
          <div ref={appearanceRef} className="relative min-w-0 w-full">
            <button
              type="button"
              className="ua-app-rail-button rounded-lg"
              onClick={() => setAppearanceOpen((open) => !open)}
              aria-expanded={appearanceOpen}
            >
              <AssetIcon name="palette" />
              <span>Appearance</span>
            </button>
            {appearanceOpen && (
              <div className="ua-app-rail-popover absolute bottom-0 left-full z-[60] ml-2 w-64 rounded-xl border p-4 shadow-2xl">
                <h2 className="text-sm font-semibold">Appearance</h2>
                <window.UAAppearanceControls
                  colorTheme={colorTheme}
                  onColorThemeChange={onColorThemeChange}
                  interfaceStyle={interfaceStyle}
                  onInterfaceStyleChange={onInterfaceStyleChange}
                  isDarkMode={isDarkMode}
                  onToggleMode={onToggleMode}
                  labelClassName="ua-app-rail-popover-label"
                />
              </div>
            )}
          </div>
          <button
            type="button"
            className="ua-app-rail-button rounded-lg text-red-500"
            onClick={onLogout}
          >
            <AssetIcon name="logout" />
            <span>Log out</span>
          </button>
        </div>
      </aside>
      <div className="mx-4 mt-4 flex items-stretch gap-2 md:hidden">
        <nav
          className="ua-workspace-switcher min-w-0 flex-1 rounded-lg"
          data-stretch="true"
          aria-label="Workspace"
        >
          {NAV_LINKS.map(([id, label, href]) => (
            <a
              key={id}
              href={`${APP_BASE}${href}`}
              className="ua-workspace-link rounded-md"
              data-active={id === "debug" ? "true" : "false"}
              aria-current={id === "debug" ? "page" : undefined}
            >
              {label}
            </a>
          ))}
        </nav>
        {/* The rail with the desktop logout is hidden at this width */}
        <button
          type="button"
          className="ua-workspace-switcher flex shrink-0 items-center justify-center rounded-lg px-3 text-red-500"
          onClick={onLogout}
          aria-label="Log out"
          title="Log out"
        >
          <AssetIcon name="logout" />
        </button>
      </div>
    </>
  );
}

function FieldTable({ title, rows }) {
  return (
    <section className="ua-stats-panel rounded-xl p-4">
      <h3 className="text-sm font-semibold">{title}</h3>
      <dl className="mt-3 grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[minmax(8rem,auto)_1fr]">
        {rows.map(([label, value]) => (
          <React.Fragment key={label}>
            <dt className="opacity-60">{label}</dt>
            <dd className="min-w-0 break-words font-medium">
              {value === null ? <span className="opacity-40">—</span> : value}
            </dd>
          </React.Fragment>
        ))}
      </dl>
    </section>
  );
}

function NameCheck() {
  const [name, setName] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);

  const check = async (event) => {
    event.preventDefault();
    const value = name.trim();
    if (!value || checking) return;
    setChecking(true);
    setError("");
    try {
      const response = await apiFetch(`${APP_BASE}/api/debug/name_check`, {
        method: "POST",
        body: JSON.stringify({ name: value }),
      });
      const payload = await response.json();
      if (!response.ok || !payload.success) {
        throw new Error(payload.error || "Unable to check that name");
      }
      setResult(payload);
    } catch (checkError) {
      setResult(null);
      setError(checkError.message || "Unable to check that name");
    } finally {
      setChecking(false);
    }
  };

  const guessitRows = result
    ? Object.entries(GUESSIT_LABELS)
        .filter(([field]) => field in result.guessit)
        .map(([field, label]) => [label, formatValue(result.guessit[field])])
    : [];

  return (
    <div className="grid gap-4">
      <form onSubmit={check} className="flex flex-col gap-2 sm:flex-row">
        <label className="min-w-0 flex-1">
          <span className="sr-only">Release name</span>
          <input
            type="text"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Example.Movie.2020.1080p.BluRay.x264-GROUP"
            maxLength={500}
            spellCheck={false}
            autoComplete="off"
            className="ua-stats-control w-full rounded-xl px-3 py-2 font-mono text-sm"
          />
        </label>
        <button
          type="submit"
          disabled={!name.trim() || checking}
          className="ua-stats-control inline-flex items-center justify-center gap-1.5 rounded-xl px-4 py-2 text-sm font-semibold disabled:opacity-40"
        >
          <AssetIcon name="debug" className="h-4 w-4" />
          {checking ? "Checking…" : "Check"}
        </button>
      </form>
      {error && (
        <p role="alert" className="text-sm text-red-500">
          {error}
        </p>
      )}
      {result && (
        <div className="grid gap-4 lg:grid-cols-2">
          <FieldTable
            title="Upload Assistant"
            rows={UA_FIELDS.map(([field, label]) => [
              label,
              formatValue(result.ua[field]),
            ])}
          />
          <FieldTable
            title="guessit (season, episode, source and more)"
            rows={guessitRows.length ? guessitRows : [["Fields", null]]}
          />
        </div>
      )}
    </div>
  );
}

function UploadPreview() {
  const [path, setPath] = useState("");
  const [trackers, setTrackers] = useState("");
  const [extraArgs, setExtraArgs] = useState("");
  const [error, setError] = useState("");
  const args = buildPreviewArgs(trackers, extraArgs);

  const openPreview = (event) => {
    event.preventDefault();
    const releasePath = path.trim();
    if (!releasePath) return;
    if (!window.UAUploadHandoff.offer(releasePath, Date.now(), args)) {
      setError(
        "This browser blocked session storage, so the preview cannot be handed to the Upload page.",
      );
      return;
    }
    window.location = `${APP_BASE}/`;
  };

  return (
    <form onSubmit={openPreview} className="grid max-w-3xl gap-3">
      <label className="grid gap-1 text-sm">
        <span className="font-medium">Release path</span>
        <input
          type="text"
          value={path}
          onChange={(event) => setPath(event.target.value)}
          placeholder="/media/Example.Movie.2020.1080p.BluRay.x264-GROUP"
          spellCheck={false}
          autoComplete="off"
          className="ua-stats-control w-full rounded-xl px-3 py-2 font-mono text-sm"
        />
      </label>
      <label className="grid gap-1 text-sm">
        <span className="font-medium">Trackers (optional)</span>
        <input
          type="text"
          value={trackers}
          onChange={(event) => setTrackers(event.target.value)}
          placeholder="Leave empty for your default trackers, e.g. AITHER, BLU"
          spellCheck={false}
          autoComplete="off"
          className="ua-stats-control w-full rounded-xl px-3 py-2 font-mono text-sm"
        />
      </label>
      <label className="grid gap-1 text-sm">
        <span className="font-medium">Extra arguments (optional)</span>
        <input
          type="text"
          value={extraArgs}
          onChange={(event) => setExtraArgs(event.target.value)}
          placeholder="--tmdb 603"
          spellCheck={false}
          autoComplete="off"
          className="ua-stats-control w-full rounded-xl px-3 py-2 font-mono text-sm"
        />
      </label>
      <div className="ua-stats-panel rounded-xl p-3 text-sm">
        <p className="opacity-60">Runs on the Upload page with</p>
        <code className="mt-1 block break-words font-mono">{args}</code>
      </div>
      {error && (
        <p role="alert" className="text-sm text-red-500">
          {error}
        </p>
      )}
      <div>
        <button
          type="submit"
          disabled={!path.trim()}
          className="ua-stats-control inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-sm font-semibold disabled:opacity-40"
        >
          <AssetIcon name="upload" className="h-4 w-4" />
          Open preview on the Upload page
        </button>
      </div>
    </form>
  );
}

function DebugApp() {
  const [isDarkMode, setIsDarkMode] = useState(window.getUAStoredTheme);
  const [colorTheme, setColorTheme] = useState(window.getUAStoredColorTheme);
  const [interfaceStyle, setInterfaceStyle] = useState(
    window.getUAStoredInterfaceStyle,
  );
  const [activeTool, setActiveTool] = useState(DEBUG_TOOLS[0].id);
  const tool = DEBUG_TOOLS.find((entry) => entry.id === activeTool);

  useEffect(() => {
    window.setUAThemeMode(isDarkMode);
  }, [isDarkMode]);

  return (
    <div
      className={`ua-config-page ua-history-page min-h-screen md:pl-20 ${isDarkMode ? "ua-mode-dark" : "ua-mode-light"}`}
    >
      <WorkspaceNav
        colorTheme={colorTheme}
        interfaceStyle={interfaceStyle}
        isDarkMode={isDarkMode}
        onColorThemeChange={(value) =>
          setColorTheme(window.setUAColorTheme(value))
        }
        onInterfaceStyleChange={(value) =>
          setInterfaceStyle(window.setUAInterfaceStyle(value))
        }
        onToggleMode={() => setIsDarkMode((current) => !current)}
        onLogout={async () => {
          try {
            const response = await window.uaApiFetch(`${APP_BASE}/logout`, {
              method: "POST",
            });
            window.location = response.redirected
              ? response.url
              : `${APP_BASE}/login`;
          } catch (_error) {
            window.location = `${APP_BASE}/login`;
          }
        }}
      />
      <main className="mx-auto max-w-[1280px] p-4 sm:p-6 lg:p-8">
        <header className="ua-stats-header border-b pb-6">
          <p className="text-xs font-semibold uppercase tracking-widest opacity-60">
            Upload Assistant
          </p>
          <h1 className="mt-1 text-2xl font-bold">Debug</h1>
          <p className="mt-1 text-sm opacity-60">
            Developer tools. Turn this section off with
            <code className="mx-1 font-semibold">webui_debug_tools</code>
            in{" "}
            <a href={`${APP_BASE}/config`} className="underline">
              Configuration
            </a>
            .
          </p>
        </header>
        <nav
          className="ua-workspace-switcher mt-5 inline-flex rounded-lg"
          aria-label="Debug tools"
        >
          {DEBUG_TOOLS.map((entry) => (
            <button
              key={entry.id}
              type="button"
              className="ua-workspace-link rounded-md"
              data-active={entry.id === activeTool ? "true" : "false"}
              aria-pressed={entry.id === activeTool}
              onClick={() => setActiveTool(entry.id)}
            >
              {entry.label}
            </button>
          ))}
        </nav>
        <section className="mt-4" aria-label={tool.label}>
          <p className="mb-4 text-sm opacity-70">{tool.description}</p>
          {tool.id === "name-check" && <NameCheck />}
          {tool.id === "upload-preview" && <UploadPreview />}
        </section>
      </main>
    </div>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(<DebugApp />);

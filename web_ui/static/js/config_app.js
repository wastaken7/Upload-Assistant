const { useEffect, useMemo, useRef, useState } = React;
const useModalFocus = window.useUAModalFocus;
const { state: apiKeyExpiryState, label: apiKeyExpiryLabel } =
  window.UAApiKeyExpiry;

const CONFIG_FIELD_RESET_EVENT = "ua-config-field-reset";
const CONFIG_COMPACT_LAYOUT_BREAKPOINT = 768;

const isMobileConfigBrowserSession = () => {
  const clientHint = navigator.userAgentData?.mobile;
  if (clientHint === true) return true;

  return /Android.*Mobile|iPhone|iPod|BlackBerry|IEMobile|Opera Mini|Mobile.*Firefox/i.test(
    navigator.userAgent || "",
  );
};

const shouldUseMobileConfigLayout = () =>
  window.innerWidth < CONFIG_COMPACT_LAYOUT_BREAKPOINT ||
  isMobileConfigBrowserSession();

// Error boundary to catch render errors and prevent blank screen (e.g. on first run in Docker)
class ConfigErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }
  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }
  render() {
    if (this.state.hasError) {
      return React.createElement(
        "div",
        {
          className:
            "min-h-screen flex flex-col items-center justify-center bg-gray-900 text-gray-100 p-8",
        },
        React.createElement(
          "h2",
          { className: "text-xl font-bold mb-4" },
          "Config loading failed",
        ),
        React.createElement(
          "p",
          { className: "text-gray-400 mb-4 max-w-md" },
          this.state.error?.message || "An unexpected error occurred",
        ),
        React.createElement(
          "button",
          {
            type: "button",
            onClick: () => window.location.reload(),
            className: "ua-accent-action px-4 py-2 rounded-lg",
          },
          "Reload page",
        ),
      );
    }
    return this.props.children;
  }
}

// Helper to lazily load a QR code library (UMD build) and return the module
function loadQRCodeLib() {
  return new Promise((resolve, reject) => {
    // If already present, resolve immediately
    if (window.qrcode || window.QRCode || window.qrcodeModule) {
      return resolve(window.qrcode || window.QRCode || window.qrcodeModule);
    }
    const script = document.createElement("script");
    script.src =
      "https://cdn.jsdelivr.net/npm/qrcode@1.5.1/build/qrcode.min.js";
    script.integrity =
      "sha384-HGmnkDZJy7mRkoARekrrj0VjEFSh9a0Z8qxGri/kTTAJkgR8hqD1lHsYSh3JdzRi";
    script.crossOrigin = "anonymous";
    script.async = true;
    script.onload = () =>
      resolve(window.qrcode || window.QRCode || window.qrcodeModule);
    script.onerror = () => reject(new Error("Failed to load qrcode library"));
    document.head.appendChild(script);
  });
}

const LucideIcon = window.UALucideIcon;
const InfoIcon = ({ className = "" }) => (
  <LucideIcon name="info" className={className} />
);

// Reflow wrapped config comments while retaining paragraphs, lists and URLs.
const formatConfigHelpText = (lines) =>
  lines
    .reduce((text, line, index) => {
      const trimmed = String(line).trim();
      if (!trimmed) return `${text.trimEnd()}\n\n`;
      const startsBlock = /^(?:[-*•]\s|\d+[.)]\s|https?:\/\/|Examples?:)/i.test(
        trimmed,
      );
      const followsExample = /^Examples?:/i.test(
        String(lines[index - 1] || "").trim(),
      );
      const separator =
        !text || text.endsWith("\n")
          ? ""
          : startsBlock || followsExample
            ? "\n"
            : " ";
      return text + separator + trimmed;
    }, "")
    .trim();

const CONFIG_HELP_SECTION_HEADINGS = {
  console_show_time: "Console logging configuration",
  write_log: "File logging configuration",
  debug: "Debug configuration",
  console_debug_show_time: "Debug console logging configuration",
  metadata_cache_enabled: "Public metadata cache",
  frame_overlay: "Screenshot overlays",
  add_audio_spectrogram: "Audio spectrograms",
};

const DESCRIPTION_HELP_OVERRIDES = {
  add_logo: "Add a TMDb show or movie logo to the top of the description.",
  hide_screenshot_header_if_only_section:
    "Hide a lone image-section header (screenshots, disc menus, spectrograms or HDR plots). Logos, text and signatures do not count. Tone-mapping notices are preserved.",
};

const getConfigHelpText = (item, pathParts) => {
  if (pathParts[0] === "TRACKERS" && item.key === "cli_alias") {
    return "Optional, case-insensitive shorthand for -tk or --trackers. The full tracker code still works. Use a unique alias without spaces or commas.";
  }
  if (
    ["DEFAULT", "TRACKERS"].includes(pathParts[0]) &&
    Object.hasOwn(DESCRIPTION_HELP_OVERRIDES, item.key)
  ) {
    return DESCRIPTION_HELP_OVERRIDES[item.key];
  }
  const sectionHeading =
    pathParts[0] === "DEFAULT"
      ? CONFIG_HELP_SECTION_HEADINGS[item.key]
      : undefined;
  const lines = (item.help || []).filter(
    (line) => String(line).trim() !== sectionHeading,
  );
  const text = formatConfigHelpText(lines);
  return pathParts[0] === "DEFAULT" && item.key === "midnightscene_api_key"
    ? text.replace(/\s*Never share or commit this token\./, "")
    : text;
};

const TRACKER_HELP_NOTE_KEYS = new Set([
  "announce_url",
  "cli_alias",
  "link_dir_name",
]);

const renderAnnounceUrlHelpText = (text) =>
  text.split(/(See:\s+https?:\/\/\S+)/i).map((part, index) => {
    const reference = part.match(/^See:\s+(https?:\/\/\S+)$/i);
    if (!reference) return part.trim();
    const href = reference[1];
    return (
      <span key={index} className="block">
        See:{" "}
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="ua-config-service-action inline-flex items-center gap-1 font-semibold hover:underline"
        >
          {href.endsWith("#how-to-export-cookies")
            ? "How to export cookies"
            : href}{" "}
          <LucideIcon name="external-link" className="h-3 w-3" />
        </a>
      </span>
    );
  });

// Tooltip component
const Tooltip = ({ children, content, className = "" }) => {
  const [isVisible, setIsVisible] = useState(false);
  const [position, setPosition] = useState({ top: 0, left: 0, arrowLeft: 0 });
  const triggerRef = useRef(null);
  const tooltipRef = useRef(null);

  const showTooltip = () => setIsVisible(true);
  const hideTooltip = () => setIsVisible(false);
  const toggleTooltip = (e) => {
    e.preventDefault();
    e.stopPropagation();
    setIsVisible((v) => !v);
  };

  useEffect(() => {
    if (isVisible && triggerRef.current && tooltipRef.current) {
      const triggerRect = triggerRef.current.getBoundingClientRect();
      const tooltipRect = tooltipRef.current.getBoundingClientRect();
      const viewportWidth = document.documentElement.clientWidth;

      let top = triggerRect.top - tooltipRect.height - 8;
      let left =
        triggerRect.left + triggerRect.width / 2 - tooltipRect.width / 2;

      // Adjust if tooltip goes off screen
      if (top < 8) {
        top = triggerRect.bottom + 8;
      }

      if (left < 8) {
        left = 8;
      } else if (left + tooltipRect.width > viewportWidth - 8) {
        left = viewportWidth - tooltipRect.width - 8;
      }

      const arrowLeft = Math.max(
        8,
        Math.min(
          triggerRect.left + triggerRect.width / 2 - left,
          tooltipRect.width - 8,
        ),
      );
      setPosition({ top, left, arrowLeft });
    }
  }, [isVisible]);

  // Dismiss tooltip on outside tap for touch devices
  useEffect(() => {
    if (!isVisible) return;
    const handleOutsideClick = (e) => {
      if (triggerRef.current && !triggerRef.current.contains(e.target)) {
        setIsVisible(false);
      }
    };
    document.addEventListener("pointerdown", handleOutsideClick);
    return () =>
      document.removeEventListener("pointerdown", handleOutsideClick);
  }, [isVisible]);

  return React.createElement(
    "div",
    { className: "relative inline-block" },
    React.createElement(
      "div",
      {
        ref: triggerRef,
        onMouseEnter: showTooltip,
        onMouseLeave: hideTooltip,
        onFocus: showTooltip,
        onBlur: hideTooltip,
        onKeyDown: (event) => {
          if (event.key === "Escape") hideTooltip();
        },
        onClick: toggleTooltip,
        className: `cursor-help ${className}`,
      },
      children,
    ),
    isVisible &&
      React.createElement(
        "div",
        {
          ref: tooltipRef,
          className:
            "fixed z-50 px-3 py-2 text-sm leading-relaxed text-white bg-gray-900 rounded-md shadow-lg pointer-events-none break-words",
          style: {
            top: `${position.top}px`,
            left: `${position.left}px`,
            width: "max-content",
            maxWidth: "min(28rem, calc(100% - 1rem))",
            whiteSpace: "pre-wrap",
          },
        },
        content,
        React.createElement("div", {
          className: "absolute w-2 h-2 bg-gray-900 transform rotate-45",
          style: {
            top:
              position.top >
              (triggerRef.current?.getBoundingClientRect().top || 0)
                ? "-4px"
                : "100%",
            left: `${position.arrowLeft}px`,
            marginLeft: "-4px",
          },
        }),
      ),
  );
};

const API_BASE = window.location.origin + "/api";
const APP_BASE = API_BASE.replace(/\/api$/, "");
const THEME_KEY = "ua_config_theme";
const storage = window.UAStorage;
const getStoredTheme = window.getUAStoredTheme;
const getStoredColorTheme = window.getUAStoredColorTheme;
const setColorTheme = window.setUAColorTheme;
const getStoredInterfaceStyle = window.getUAStoredInterfaceStyle;
const setInterfaceStyle = window.setUAInterfaceStyle;

const WorkspaceSwitcher = ({ activeWorkspace, isDarkMode, stretch }) => {
  const workspaces = [
    { id: "upload", label: "Upload", href: `${APP_BASE}/` },
    { id: "config", label: "Configuration", href: `${APP_BASE}/config` },
    { id: "stats", label: "Stats", href: `${APP_BASE}/stats` },
    { id: "history", label: "History", href: `${APP_BASE}/history` },
    ...(window.UA_DEBUG_TOOLS
      ? [{ id: "debug", label: "Debug", href: `${APP_BASE}/debug` }]
      : []),
  ];

  return (
    <nav
      className="ua-workspace-switcher rounded-lg"
      data-mode={isDarkMode ? "dark" : "light"}
      data-stretch={stretch ? "true" : "false"}
      aria-label="Workspace"
    >
      {workspaces.map((workspace) => {
        const isActive = workspace.id === activeWorkspace;
        return (
          <a
            key={workspace.id}
            href={workspace.href}
            className="ua-workspace-link rounded-md"
            data-active={isActive ? "true" : "false"}
            aria-current={isActive ? "page" : undefined}
            onClick={isActive ? (event) => event.preventDefault() : undefined}
          >
            {workspace.label}
          </a>
        );
      })}
    </nav>
  );
};

const RailUploadIcon = () => <RailAssetIcon name="upload" />;

const RailAssetIcon = ({ name }) => (
  <LucideIcon name={name} className="h-5 w-5" />
);

const RailHelpIcon = () => <RailAssetIcon name="help" />;

const RailUpdateIcon = () => <LucideIcon name="download" className="h-5 w-5" />;

const RailChangelogIcon = () => <RailAssetIcon name="changelog" />;

const RailStatsIcon = () => <RailAssetIcon name="stats" />;

const RailLogoutIcon = () => <RailAssetIcon name="logout" />;

function ConfigApplicationRail({
  trackers,
  onOpenTracker,
  isMobileLayout,
  colorTheme,
  onColorThemeChange,
  interfaceStyle,
  onInterfaceStyleChange,
  isDarkMode,
  onToggleMode,
  updateStatus,
  onOpenUpdate,
  onOpenHelp,
  onLogout,
}) {
  const [isAppearanceOpen, setIsAppearanceOpen] = useState(false);
  const appearanceRef = useRef(null);

  useEffect(() => {
    if (!isAppearanceOpen) return undefined;
    const closeWhenOutside = (event) => {
      if (!appearanceRef.current?.contains(event.target)) {
        setIsAppearanceOpen(false);
      }
    };
    const closeOnEscape = (event) => {
      if (event.key === "Escape") setIsAppearanceOpen(false);
    };
    document.addEventListener("pointerdown", closeWhenOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeWhenOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [isAppearanceOpen]);

  return (
    <aside
      className={`ua-app-rail fixed inset-y-0 left-0 z-30 w-20 flex-col border-r ${isMobileLayout ? "hidden" : "flex"}`}
      aria-label="Application navigation"
    >
      <div className="ua-app-rail-brand flex h-20 shrink-0 flex-col items-center justify-center gap-1 border-b px-2">
        <img
          src={window.UA_LOGO_URL || "/static/img/logo.svg"}
          alt="Upload Assistant"
          className="h-8 w-8"
        />
        {window.UA_APP_VERSION && (
          <span className="text-[0.65rem] font-semibold opacity-60">
            {window.UA_APP_VERSION}
          </span>
        )}
      </div>

      <nav className="grid gap-1 p-2" aria-label="Workspaces">
        <a href={`${APP_BASE}/`} className="ua-app-rail-button rounded-lg">
          <RailUploadIcon />
          <span>Upload</span>
        </a>
        <a
          href={`${APP_BASE}/config`}
          className="ua-app-rail-button rounded-lg"
          data-active="true"
          aria-current="page"
          onClick={(event) => event.preventDefault()}
        >
          <RailAssetIcon name="config" />
          <span>Config</span>
        </a>
        <a href={`${APP_BASE}/stats`} className="ua-app-rail-button rounded-lg">
          <RailStatsIcon />
          <span>Stats</span>
        </a>
        <a
          href={`${APP_BASE}/history`}
          className="ua-app-rail-button rounded-lg"
        >
          <RailAssetIcon name="history" />
          <span>History</span>
        </a>
        {window.UA_DEBUG_TOOLS && (
          <a
            href={`${APP_BASE}/debug`}
            className="ua-app-rail-button rounded-lg"
          >
            <RailAssetIcon name="debug" />
            <span>Debug</span>
          </a>
        )}
      </nav>

      <div className="min-h-4 flex-1"></div>

      <div className="ua-app-rail-footer grid shrink-0 gap-1 border-t p-2">
        <window.UAApiKeyAlerts
          trackers={trackers}
          appBase={APP_BASE}
          onOpenTracker={onOpenTracker}
        />
        <button
          type="button"
          className={`ua-app-rail-button rounded-lg ${updateStatus?.update_available ? "ua-update-rail-button" : ""}`}
          onClick={onOpenUpdate}
          aria-haspopup="dialog"
          title={
            updateStatus?.update_available
              ? `${updateStatus.latest_version} is available`
              : "View release history"
          }
        >
          {updateStatus?.update_available ? (
            <RailUpdateIcon />
          ) : (
            <RailChangelogIcon />
          )}
          <span>{updateStatus?.update_available ? "Update" : "Changelog"}</span>
        </button>
        <button
          type="button"
          className="ua-app-rail-button rounded-lg"
          onClick={onOpenHelp}
          aria-haspopup="dialog"
        >
          <RailHelpIcon />
          <span>Help</span>
        </button>
        <div ref={appearanceRef} className="relative min-w-0 w-full">
          <button
            type="button"
            className="ua-app-rail-button rounded-lg"
            onClick={() => setIsAppearanceOpen((open) => !open)}
            aria-expanded={isAppearanceOpen}
          >
            <RailAssetIcon name="palette" />
            <span>Appearance</span>
          </button>
          {isAppearanceOpen && (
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
          <RailLogoutIcon />
          <span>Log out</span>
        </button>
      </div>
    </aside>
  );
}

const DEFAULT_WORKFLOW_GROUPS = [
  {
    id: "general",
    label: "General",
    headings: [
      "MAIN SETTINGS",
      "WEBUI SETTINGS",
      "LOGGING",
      "EXTERNAL TOOL PATHS",
    ],
  },
  {
    id: "metadata",
    label: "Metadata Services",
    headings: [
      "METADATA API CREDENTIALS",
      "ARR INTEGRATION",
      "METADATA CACHING",
      "MUSIC METADATA",
      "XXX METADATA",
    ],
  },
  {
    id: "image-hosting",
    label: "Image Hosting",
    headings: ["IMAGE HOSTING"],
  },
  {
    id: "screenshots",
    label: "Screenshot Handling",
    headings: [
      "SCREENSHOT CAPTURE AND PROCESSING",
      "SCREENSHOT ENHANCEMENTS",
      "DISC MENU SCREENSHOTS",
      "XXX CONTACT SHEETS",
    ],
  },
  {
    id: "descriptions",
    label: "Description Formatting",
    headings: [
      "GENERAL DESCRIPTION SETTINGS",
      "PACK DESCRIPTIONS",
      "DESCRIPTION HEADERS AND OVERRIDES",
      "BLU-RAY SETTINGS",
      "AUDIO SPECTROGRAMS AND HDR PLOTS",
    ],
  },
  {
    id: "upload",
    label: "Upload Workflow",
    headings: [
      "TRACKER SEARCH AND IMPORT",
      "PROWLARR CREDENTIAL FALLBACK",
      "TRACKER CHECKS AND UPLOAD",
      "TORRENT CREATION",
      "POST-UPLOAD",
    ],
  },
  {
    id: "notifications",
    label: "Notifications",
    headings: ["NOTIFICATIONS"],
  },
];

const TRACKER_NAVIGATION_GROUPS = [
  { id: "default", label: "Default Trackers" },
  { id: "configured", label: "Configured Trackers" },
  { id: "available", label: "Available Trackers" },
];

const USENET_INDEXER_NAMES = new Set([
  "CURUPIRA",
  "DRUNKENSLUG",
  "NZBGEEK",
  "SUIO",
]);

const getTrackerDestinationType = (tracker) => {
  const explicitType = String(tracker?.destination_type || "").toLowerCase();
  if (explicitType === "usenet" || explicitType === "torrent") {
    return explicitType;
  }
  return USENET_INDEXER_NAMES.has(String(tracker?.name || "").toUpperCase())
    ? "usenet"
    : "torrent";
};

const TRACKER_CATEGORY_OPTIONS = [
  { id: "MOVIE", label: "Movies" },
  { id: "TV", label: "TV" },
  { id: "BOOK", label: "Books" },
  { id: "GAME", label: "Games" },
  { id: "MUSIC", label: "Music" },
  { id: "XXX", label: "Adult" },
];

const getTrackerCategories = (tracker) => {
  const categories = Array.isArray(tracker?.supported_categories)
    ? tracker.supported_categories
    : [];
  const normalized = new Set(
    categories
      .map((category) =>
        String(category || "")
          .trim()
          .toUpperCase(),
      )
      .filter(Boolean),
  );
  const ordered = TRACKER_CATEGORY_OPTIONS.filter((category) =>
    normalized.has(category.id),
  );
  const knownIds = new Set(
    TRACKER_CATEGORY_OPTIONS.map((category) => category.id),
  );
  const unknown = Array.from(normalized)
    .filter((category) => !knownIds.has(category))
    .sort()
    .map((category) => ({ id: category, label: category }));
  return [...ordered, ...unknown];
};

const CONFIG_SECTION_LABELS = {
  IMAGES: "Tracker Database Icons",
  TRACKERS: "Trackers",
  TORRENT_CLIENTS: "Torrent Clients",
  USENET: "Usenet Uploads",
};

const CONFIG_BLOCK_LABELS = {
  qbittorrent: "qBittorrent",
  qbittorrent_searching: "qBittorrent (searching)",
  rtorrent: "rTorrent",
};

const TORRENT_CLIENT_TEMPLATE_LABELS = {
  qbittorrent: "qBittorrent",
  rtorrent: "rTorrent",
  deluge: "Deluge",
  transmission: "Transmission",
  watch: "Watch Folder",
};

const TORRENT_CLIENT_TYPE_LABELS = {
  qbit: "qBittorrent",
  rtorrent: "rTorrent",
  deluge: "Deluge",
  transmission: "Transmission",
  watch: "Watch Folder",
};

const METADATA_CACHE_SERVICE_LABELS = {
  tmdb: "TMDb",
  imdb: "IMDb",
  tvdb: "TVDb",
  tvmaze: "TVmaze",
  anilist: "AniList",
  douban: "Douban",
  thexem: "TheXEM",
  igdb: "IGDB",
  steam: "Steam",
  gazellegames: "GazelleGames",
  google_books: "Google Books",
  openlibrary: "OpenLibrary",
  myanonamouse: "MyAnonamouse",
  musicbrainz: "MusicBrainz",
  discogs: "Discogs",
  tpdb: "ThePornDB",
  blvckout: "BLVCKOUT",
};

const METADATA_CACHE_SERVICE_GROUPS = [
  {
    label: "Film, TV & Anime",
    services: ["tmdb", "imdb", "tvdb", "tvmaze", "anilist", "douban", "thexem"],
  },
  { label: "Games", services: ["igdb", "steam", "gazellegames"] },
  {
    label: "Books, Audiobooks & Comics",
    services: ["google_books", "openlibrary", "myanonamouse"],
  },
  { label: "Music", services: ["musicbrainz", "discogs"] },
  { label: "Adult", services: ["tpdb", "blvckout"] },
];

const CONFIG_HEADING_LABELS = {
  "MAIN SETTINGS": "Main Settings",
  "WEBUI SETTINGS": "WebUI Settings",
  LOGGING: "Logging",
  "METADATA API CREDENTIALS": "Metadata API Credentials",
  "ARR INTEGRATION": "ARR Integration",
  "EXTERNAL TOOL PATHS": "External Tool Paths",
  "CLIENT SELECTION": "Client Selection",
  "METADATA CACHING": "Metadata Caching",
  "MUSIC METADATA": "Music Metadata",
  "XXX METADATA": "XXX Metadata",
  "TRACKER SEARCH AND IMPORT": "Tracker Search and Import",
  "PROWLARR CREDENTIAL FALLBACK": "Prowlarr Credential Fallback",
  "IMAGE HOSTING": "Image Hosting",
  "SCREENSHOT CAPTURE AND PROCESSING": "Screenshot Capture and Processing",
  "SCREENSHOT ENHANCEMENTS": "Screenshot Enhancements",
  "DISC MENU SCREENSHOTS": "Disc Menu Screenshots",
  "XXX CONTACT SHEETS": "XXX Contact Sheets",
  "GENERAL DESCRIPTION SETTINGS": "General Description Settings",
  "PACK DESCRIPTIONS": "Pack Descriptions",
  "DESCRIPTION HEADERS AND OVERRIDES": "Description Headers and Overrides",
  "BLU-RAY SETTINGS": "Blu-ray Settings",
  "AUDIO SPECTROGRAMS AND HDR PLOTS": "Audio Spectrograms and HDR Plots",
  "TRACKER CHECKS": "Tracker Checks",
  "TORRENT CREATION": "Torrent Creation",
  "TRACKER CHECKS AND UPLOAD": "Tracker Checks and Upload",
  "UPLOAD BEHAVIOUR": "Upload Behaviour",
  "UPLOAD CONSOLE OUTPUT": "Upload Console Output",
  "POST-UPLOAD": "Post-Upload",
  NOTIFICATIONS: "Notifications",
  "GENERAL SETTINGS": "General Settings",
  "SERVER CONNECTION": "Server Connection",
  "ARCHIVING AND PARITY": "Archiving and Parity",
  "UPLOADER AND VERIFICATION": "Uploader and Verification",
  "BINARY PATHS": "Binary Paths",
  "OUTPUT PATHS": "Output Paths",
};

const CONFIG_HEADING_DESCRIPTIONS = {
  "WEBUI SETTINGS":
    "Choose what UA records for Stats and History. Changes to browser disconnect behavior and prompt timeout apply to newly started WebUI uploads.",
  "EXTERNAL TOOL PATHS":
    "Optional executable overrides. Leave fields blank to use automatically managed tools or executables on the system PATH. Check Tools detects their availability without downloading or installing anything.",
  "PROWLARR CREDENTIAL FALLBACK":
    "Use enabled Prowlarr indexers as a live fallback for missing tracker API keys and cookies. Values remain in memory and local credentials take precedence.",
};

const EXTERNAL_TOOL_KEYS = [
  "ffmpeg_path",
  "ffprobe_path",
  "mediainfo_path",
  "bdinfo_path",
  "mkbrr_path",
  "dovi_tool_path",
  "hdr10plus_tool_path",
  "unrar_path",
];

const normalizeConfigHeading = (value) =>
  String(value || "")
    .trim()
    .toUpperCase();

const formatConfigHeading = (value) => {
  const normalized = normalizeConfigHeading(value);
  return CONFIG_HEADING_LABELS[normalized] || formatDisplayLabel(value);
};

const getConfigHeadingDescription = (value) =>
  CONFIG_HEADING_DESCRIPTIONS[normalizeConfigHeading(value)] || "";

const UPLOAD_WORKFLOW_HEADING_ORDER = [
  "TRACKER SEARCH AND IMPORT",
  "PROWLARR CREDENTIAL FALLBACK",
  "TRACKER CHECKS",
  "TORRENT CREATION",
  "UPLOAD BEHAVIOUR",
  "UPLOAD CONSOLE OUTPUT",
  "POST-UPLOAD",
];

const UPLOAD_CONSOLE_OUTPUT_KEYS = new Set([
  "show_upload_duration",
  "print_tracker_messages",
  "print_tracker_links",
]);

const prepareUploadWorkflowItems = (items) => {
  const preparedItems = [];
  for (const item of items || []) {
    const heading = normalizeConfigHeading(
      item?.subsection === true ? item.key : item?.subsection,
    );
    if (item?.subsection === true && heading === "TRACKER SEARCH AND IMPORT") {
      preparedItems.push({
        ...item,
        children: (item.children || []).slice().sort((left, right) => {
          if (left.key === "tracker_description_mode") return -1;
          if (right.key === "tracker_description_mode") return 1;
          return 0;
        }),
      });
      continue;
    }
    if (item?.subsection !== true || heading !== "TRACKER CHECKS AND UPLOAD") {
      preparedItems.push(item);
      continue;
    }

    const uploadBehaviourStart = (item.children || []).findIndex(
      (child) => child.key === "upload_order",
    );
    if (uploadBehaviourStart <= 0) {
      preparedItems.push(item);
      continue;
    }

    // Keep the upstream config subsection intact and split it only for WebUI
    // presentation. Static subsections still save their children under DEFAULT.
    const uploadBehaviourItems = item.children.slice(uploadBehaviourStart);
    const consoleOutputItems = uploadBehaviourItems.filter((child) =>
      UPLOAD_CONSOLE_OUTPUT_KEYS.has(child.key),
    );
    preparedItems.push({
      ...item,
      key: "TRACKER CHECKS",
      children: item.children.slice(0, uploadBehaviourStart),
    });
    preparedItems.push({
      ...item,
      key: "UPLOAD BEHAVIOUR",
      children: uploadBehaviourItems.filter(
        (child) => !UPLOAD_CONSOLE_OUTPUT_KEYS.has(child.key),
      ),
    });
    if (consoleOutputItems.length > 0) {
      preparedItems.push({
        ...item,
        key: "UPLOAD CONSOLE OUTPUT",
        children: consoleOutputItems,
      });
    }
  }

  const headingOrder = new Map(
    UPLOAD_WORKFLOW_HEADING_ORDER.map((heading, index) => [heading, index]),
  );
  return preparedItems
    .map((item, originalIndex) => ({ item, originalIndex }))
    .sort((left, right) => {
      const leftHeading = normalizeConfigHeading(
        left.item?.subsection === true ? left.item.key : left.item?.subsection,
      );
      const rightHeading = normalizeConfigHeading(
        right.item?.subsection === true
          ? right.item.key
          : right.item?.subsection,
      );
      const leftOrder = headingOrder.get(leftHeading);
      const rightOrder = headingOrder.get(rightHeading);
      return (
        (leftOrder ?? Number.MAX_SAFE_INTEGER) -
          (rightOrder ?? Number.MAX_SAFE_INTEGER) ||
        left.originalIndex - right.originalIndex
      );
    })
    .map(({ item }) => item);
};

const getDefaultItemGroupId = (item) => {
  const heading = normalizeConfigHeading(
    item?.subsection === true ? item.key : item?.subsection,
  );
  if (heading === "CLIENT SELECTION") return "torrent-clients";
  const group = DEFAULT_WORKFLOW_GROUPS.find((candidate) =>
    candidate.headings.includes(heading),
  );
  return group?.id || "other";
};

const getDefaultNavigationGroups = (section) => {
  if (!section || section.section !== "DEFAULT") return [];
  const presentGroupIds = new Set(
    (section.items || []).map(getDefaultItemGroupId),
  );
  const groups = DEFAULT_WORKFLOW_GROUPS.filter((group) =>
    presentGroupIds.has(group.id),
  );
  if (presentGroupIds.has("other")) {
    groups.push({ id: "other", label: "Other", headings: [] });
  }
  return groups;
};

const getConfigSectionLabel = (sectionName) =>
  CONFIG_SECTION_LABELS[String(sectionName || "").toUpperCase()] ||
  formatDisplayLabel(sectionName);

const getConfigBlockLabel = (blockName) =>
  CONFIG_BLOCK_LABELS[String(blockName || "").toLowerCase()] ||
  String(blockName || "");

// Local CSRF cache used by fallback `apiFetch` when `uaApiFetch` isn't present.
let localCsrf = null;
const loadLocalCsrf = async (force = false) => {
  if (localCsrf && !force) return;
  try {
    const r = await fetch(`${API_BASE}/csrf_token`, {
      credentials: "same-origin",
    });
    if (!r.ok) return;
    const d = await r.json();
    localCsrf = d && d.csrf_token ? String(d.csrf_token) : null;
  } catch (e) {
    // ignore
  }
};

// Prefer shared `uaApiFetch` when available (provides CSRF handling and retry-on-auth-fail),
// otherwise fall back to a local implementation.
const apiFetch =
  (typeof window !== "undefined" && window.uaApiFetch) ||
  (async (url, options = {}) => {
    // Local fallback: load CSRF token once and retry on 401/403 once.
    await loadLocalCsrf();
    const headers = { ...(options.headers || {}) };
    if (localCsrf) headers["X-CSRF-Token"] = localCsrf;
    let response = await fetch(url, {
      ...options,
      headers,
      credentials: "same-origin",
    });
    if (response.status === 401 || response.status === 403) {
      await loadLocalCsrf(true);
      const headers2 = { ...(options.headers || {}) };
      if (localCsrf) headers2["X-CSRF-Token"] = localCsrf;
      response = await fetch(url, {
        ...options,
        headers: headers2,
        credentials: "same-origin",
      });
    }
    return response;
  });

// Use shared loader when available; otherwise provide a no-op fallback.
const loadCsrfToken =
  (typeof window !== "undefined" && window.loadCsrfToken) || (async () => {});

const sensitiveKeyPattern =
  /(api|username|password|announce_url|rss_key|passkey|qui_proxy_url|userhash|secret|token|client_id|login_answer|rtorrent_url|webhook|user_key|ntfy_topic|^cookies$)/i;
const isSensitiveKey = (key) => sensitiveKeyPattern.test(key || "");
const isTorrentClientUserPass = (key, pathParts) =>
  pathParts.includes("TORRENT_CLIENTS") && /(user|pass)/i.test(key || "");
const isSensitiveKeyForPath = (key, pathParts) =>
  isSensitiveKey(key) || isTorrentClientUserPass(key, pathParts);
const isReadOnlyKeyForPath = (key, pathParts) =>
  pathParts.includes("TORRENT_CLIENTS") && key === "torrent_client";
const SCREENSHOT_OVERLAY_CHOICES = {
  overlay_position: [
    ["left", "Left"],
    ["right", "Right"],
  ],
  overlay_layout: [
    ["stacked", "Stacked"],
    ["single_line", "Single line"],
  ],
};
const DISPLAY_LABEL_OVERRIDES = {
  webui_keep_uploads_on_disconnect: "Keep Uploads on Disconnect",
  webui_unattended_prompt_timeout: "Unattended Prompt Timeout (minutes)",
  frame_overlay: "Enable Frame Overlay",
  overlay_position: "Alignment",
  overlay_layout: "Layout",
  overlay_frame_number: "Frame Number",
  overlay_frame_type: "Frame Type",
  overlay_timestamp: "Timestamp",
  overlay_tonemapped: "Tonemapped Label",
  tag_overrides: "Release Group Overrides",
  hide_screenshot_header_if_only_section: "Hide Standalone Image Header",
  multiScreens: "Multiple Screenshots",
  pack_mediainfo: "Pack MediaInfo Without Screenshots",
  charLimit: "Character Limit",
  fileLimit: "File Limit",
  processLimit: "Process Limit",
  dalexni_api: "Dalexni API Key",
  catbox_userhash: "Catbox Userhash (optional)",
  freeimage_api: "freeimage.host API Key",
  imgbb_api: "ImgBB API Key",
  lensdump_api: "LensDump API Key",
  lostimg_api: "LostImg API Key",
  luminapix_api: "LuminaPix API Key",
  midnightscene_api_key: "MidnightScene API Key",
  onlyimage_api: "OnlyImage API Key",
  passtheima_ge_api: "PassTheImage API Key",
  ptscreens_api: "PTScreens API Key",
  seedpool_cdn_api: "Seedpool CDN API Key",
  sharex_api_key: "ShareX API Key",
  thrimg_api: "THRImg API Key",
  utppm_api: "UTPPM API Key",
  zipline_api_key: "Zipline API Key",
  ggn_api_key: "GazelleGames API Key",
  tpdb_api_key: "ThePornDB API Key",
  blvckout_api_key: "BLVCKOUT API Key",
  xxx_metadata_lookup: "Look Up XXX Metadata",
  xxx_generate_names: "Name Non-Scene XXX Releases",
  audible_domain: "Audible Marketplace Domain",
  ffmpeg_path: "FFmpeg",
  ffprobe_path: "FFprobe",
  mediainfo_path: "MediaInfo",
  bdinfo_path: "BDInfo",
  mkbrr_path: "mkbrr",
  dovi_tool_path: "Dolby Vision Tool",
  hdr10plus_tool_path: "HDR10+ Tool",
  unrar_path: "UnRAR",
  "7z_path": "7-Zip Path",
  skip_auto_torrent_personalrelease: "Skip Auto Torrent Personal Release",
};
const DISPLAY_WORD_LABELS = {
  api: "API",
  bdinfo: "BDInfo",
  bhd: "BHD",
  bluray: "Blu-ray",
  btn: "BTN",
  cdn: "CDN",
  cbr: "CBR",
  cbz: "CBZ",
  desc: "Description",
  dir: "Directory",
  discogs: "Discogs",
  dvd: "DVD",
  ffmpeg: "FFmpeg",
  ffprobe: "FFprobe",
  hdr: "HDR",
  id: "ID",
  ids: "IDs",
  igdb: "IGDB",
  imdb: "IMDb",
  imgbb: "ImgBB",
  img: "Image",
  libplacebo: "libplacebo",
  mal: "MAL",
  mam: "MAM",
  mediainfo: "MediaInfo",
  mkbrr: "mkbrr",
  musicbrainz: "MusicBrainz",
  myanonamouse: "MyAnonamouse",
  nntp: "NNTP",
  nyuu: "Nyuu",
  nzb: "NZB",
  par: "PAR",
  par2: "PAR2",
  pesto: "pesto",
  predb: "PreDB",
  ptgen: "PTGen",
  qbit: "qBit",
  qbittorrent: "qBittorrent",
  qui: "qui",
  rar: "RAR",
  rpc: "RPC",
  rss: "RSS",
  rtorrent: "rTorrent",
  sdr: "SDR",
  sfx: "SFX",
  sharex: "ShareX",
  ssl: "SSL",
  tmp: "Temporary",
  tmdb: "TMDb",
  ttl: "TTL",
  tvdb: "TVDb",
  tvmaze: "TVmaze",
  unit3d: "UNIT3D",
  unrar: "UnRAR",
  url: "URL",
  urls: "URLs",
  usenet: "Usenet",
  webp: "WebP",
  xxx: "XXX",
};
const formatDisplayLabel = (key) => {
  if (!key) return key;
  if (DISPLAY_LABEL_OVERRIDES[key]) return DISPLAY_LABEL_OVERRIDES[key];
  return String(key)
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .split("_")
    .map((word) => {
      const normalized = word.toLowerCase();
      return (
        DISPLAY_WORD_LABELS[normalized] ||
        word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
      );
    })
    .join(" ");
};

const formatConfigFieldLabel = (key, pathParts = []) => {
  if (pathParts[0] === "IMAGES") {
    const databaseImageLabels = {
      imdb_75: "IMDb Image URL",
      tmdb_75: "TMDb Image URL",
      tvdb_75: "TVDb Image URL",
      tvmaze_75: "TVmaze Image URL",
      mal_75: "MyAnimeList Image URL",
    };
    if (databaseImageLabels[key]) return databaseImageLabels[key];
  }
  if (pathParts.includes("metadata_cache_services")) {
    const serviceFieldLabels = {
      enabled: "Caching enabled",
      ttl_hours: "Cache lifetime (hours)",
      localized_ttl_hours: "Localized data lifetime (hours)",
    };
    if (serviceFieldLabels[key]) return serviceFieldLabels[key];
  }
  if (pathParts.includes("TORRENT_CLIENTS")) {
    const torrentClientFieldLabels = {
      qui_proxy_url: "qui Proxy URL",
      qbit_url: "qBittorrent URL",
      qbit_port: "qBittorrent Port",
      qbit_user: "qBittorrent Username",
      qbit_pass: "qBittorrent Password",
      qbit_api_key: "qBittorrent API Key",
      qbit_tag: "qBittorrent Tag",
      qbit_cat: "qBittorrent Category",
      qbit_cross_tag: "Cross-Seed Tag",
      qbit_cross_cat: "Cross-Seed Category",
      rtorrent_url: "rTorrent URL",
      rtorrent_label: "rTorrent Label",
      deluge_url: "Deluge URL",
      deluge_port: "Deluge Port",
      deluge_user: "Deluge Username",
      deluge_pass: "Deluge Password",
      transmission_protocol: "Transmission Protocol",
      transmission_username: "Transmission Username",
      transmission_password: "Transmission Password",
      transmission_host: "Transmission Host",
      transmission_port: "Transmission Port",
      transmission_path: "Transmission RPC Path",
      transmission_label: "Transmission Label",
      torrent_storage_dir: "Torrent Storage Directory",
      super_seed_trackers: "Super-Seed Trackers",
      use_tracker_as_tag: "Use Tracker as Tag",
      linked_folder: "Linked Folders",
      local_path: "Local Paths",
      remote_path: "Remote Paths",
      match_existing_content: "Match Existing Content",
      watch_folder: "Watch Folder",
    };
    if (torrentClientFieldLabels[key]) return torrentClientFieldLabels[key];
  }
  if (pathParts.includes("TRACKERS")) {
    const trackerFieldLabels = {
      cli_alias: "CLI Alias",
      ApiUser: "API User",
      api_key: "API Key",
      api_url: "API URL",
      api_upload: "API Upload",
      announce_url: "Announce URL",
      my_announce_url: "Personal Announce URL",
      bhd_rss_key: "BHD RSS Key",
      bioma_api_key: "Bioma API Key",
      image_host_api_key: "Image Host API Key",
      ptgen_api: "PTGen API Key",
      use_for_search: "Use for Search",
      link_dir_name: "Link Directory Name",
      doubleup: "Double Upload",
      modq: "Moderator Queue",
      allow_ext_subtitles: "Allow External Subtitles",
      internal_dupe_exemption: "Internal Dupe Exemption",
      full_mediainfo: "Full MediaInfo",
      use_metadata_name: "Use Metadata Name",
      use_spanish_title: "Use Spanish Title",
      use_german_title: "Use German Title",
      use_italian_title: "Use Italian Title",
      add_web_source_to_desc: "Add Web Source to Description",
      standard_description: "Standard Description",
      multiScreens: "Multiple Screenshots",
      charLimit: "Character Limit",
      fileLimit: "File Limit",
      processLimit: "Process Limit",
      add_bluray_link: "Add Blu-ray Link",
      use_bluray_images: "Use Blu-ray Images",
      bluray_image_size: "Blu-ray Image Size",
      add_audio_spectrogram: "Add Audio Spectrogram",
      audio_spectrogram_header: "Audio Spectrogram Header",
      dynamic_hdr_plot_header: "Dynamic HDR Plot Header",
      add_dynamic_hdr_plot: "Add Dynamic HDR Plot",
      inject_delay: "Injection Delay",
      daily_api_hit_limit: "Daily API Request Limit",
      image_count: "Image Count",
      user_id: "User ID",
    };
    if (trackerFieldLabels[key]) return trackerFieldLabels[key];
  }
  return formatDisplayLabel(key);
};

const INLINE_FIELD_HELP = {
  tmdb_api: {
    required: true,
    description: "Create an API key in your TMDb account settings.",
    href: "https://www.themoviedb.org/settings/api",
    linkLabel: "Get a TMDb API key",
  },
  tvdb_api: {
    description: "Sign up for an API key to enable TVDb metadata.",
    href: "https://www.thetvdb.com/api-information/signup",
    linkLabel: "Get a TVDb API key",
  },
  tvdb_token: {
    description:
      "Generate a token through the TVDb v4 login endpoint; enter only your API key and leave the PIN unchanged.",
    href: "https://thetvdb.github.io/v4-api/#/Login/post_login",
    linkLabel: "Open the TVDb login documentation",
  },
  google_books_api_key: {
    description:
      "Enable the Google Books API and create an API key for book metadata.",
    href: "https://console.cloud.google.com/apis/library/books.googleapis.com",
    linkLabel: "Open Google Cloud",
    linkOnNewLine: true,
  },
  tpdb_api_key: {
    description:
      "Create a ThePornDB API token for XXX scene and movie metadata: title, studio, performers, tags, synopsis, cover and banner.",
    href: "https://theporndb.net/register",
    linkLabel: "Sign up at ThePornDB",
    linkOnNewLine: true,
  },
  blvckout_api_key: {
    description:
      "A BLVCKOUT API key with read permission, for XXX movie metadata.",
  },
  twitch_client_id: {
    description:
      "Create a Twitch application to obtain credentials for IGDB metadata.",
    href: "https://dev.twitch.tv/console",
    linkLabel: "Open the Twitch Developer Console",
    linkOnNewLine: true,
  },
  twitch_client_secret: {
    description:
      "Use the client secret from the Twitch application configured for IGDB metadata.",
    href: "https://dev.twitch.tv/console",
    linkLabel: "Open the Twitch Developer Console",
    linkOnNewLine: true,
  },
  mam_api_key: {
    description:
      "Enter your MyAnonamouse API key or mam_id session cookie. Find it under Preferences › Security › View IP locked session cookie.",
  },
  ggn_api_key: {
    description:
      "Enter a GazelleGames API key with no write permissions to enable game metadata enrichment.",
  },
  btn_api: {
    description:
      "Enter the BTN API key used to retrieve metadata from BroadcasTheNet.",
  },
  prowlarr_url: {
    description:
      "Enter the Prowlarr base URL. The connection is used only when both fields are set.",
  },
  prowlarr_api_key: {
    description:
      "Used to read enabled indexer credentials at the start of each run. Retrieved values are never saved by UA.",
  },
};

const imageHostApiKeys = {
  catbox: ["catbox_userhash"],
  freeimage: ["freeimage_api"],
  imgbb: ["imgbb_api"],
  lensdump: ["lensdump_api"],
  lostimg: ["lostimg_api"],
  luminapix: ["luminapix_api"],
  ptscreens: ["ptscreens_api"],
  onlyimage: ["onlyimage_api"],
  dalexni: ["dalexni_api"],
  passtheimage: ["passtheima_ge_api"],
  zipline: ["zipline_url", "zipline_api_key"],
  midnightscene: ["midnightscene_api_key"],
  seedpool_cdn: ["seedpool_cdn_api"],
  sharex: ["sharex_url", "sharex_api_key"],
  thrimg: ["thrimg_api"],
  utppm: ["utppm_api"],
};

const REDUNDANT_IMAGE_HOST_API_HELP_KEYS = new Set([
  ...Object.values(imageHostApiKeys)
    .flat()
    .filter(
      (key) =>
        (key.endsWith("_api") || key.endsWith("_api_key")) &&
        key !== "midnightscene_api_key",
    ),
  "sharex_url",
  "zipline_url",
]);

const IMAGE_HOST_LABELS = {
  catbox: "Catbox",
  dalexni: "Dalexni",
  freeimage: "freeimage.host",
  imgbb: "ImgBB",
  imgbox: "Imgbox",
  lensdump: "LensDump",
  lostimg: "LostImg",
  luminapix: "LuminaPix",
  midnightscene: "MidnightScene",
  onlyimage: "OnlyImage",
  passtheimage: "PassTheImage",
  pixhost: "Pixhost",
  ptscreens: "PTScreens",
  seedpool_cdn: "Seedpool CDN",
  sharex: "ShareX",
  thrimg: "THRImg",
  utppm: "UTPPM",
  zipline: "Zipline",
};

const TRACKER_DESCRIPTION_MODE_OPTIONS = [
  { value: "", label: "Select an import mode..." },
  { value: "ids", label: "IDs and metadata only" },
  { value: "images", label: "IDs, metadata and screenshots" },
  { value: "text", label: "IDs, metadata and description text" },
  {
    value: "text_and_images",
    label: "IDs, metadata, description text and screenshots",
  },
];

const trackerDefaultOverrideKeys = new Set([
  "add_audio_spectrogram",
  "add_bluray_link",
  "add_dynamic_hdr_plot",
  "add_logo",
  "audio_spectrogram_header",
  "bluray_image_size",
  "charLimit",
  "custom_description_header",
  "custom_footer",
  "custom_header",
  "custom_signature",
  "disc_menu_header",
  "dynamic_hdr_plot_header",
  "episode_overview",
  "fileLimit",
  "inject_delay",
  "logo_size",
  "mediainfo_header",
  "multiScreens",
  "pack_thumb_size",
  "processLimit",
  "screens_per_row",
  "screenshot_header",
  "thumbnail_size",
  "tonemapped_header",
  "use_bluray_images",
  "user_description",
]);

// Mapping from tracker acronyms to full names
const trackerNameMap = {
  AITHER: "Aither",
  ALPHARATIO: "AlphaRatio",
  AMIGOSSHARE: "Amigos Share Club",
  ANIMECOVE: "AnimeCove",
  ANTHELION: "Anthelion",
  ASIANCINEMA: "AsianCinema",
  AVISTAZ: "AvistaZ",
  BEYONDHD: "BeyondHD",
  BITHDTV: "BitHDTV",
  BITPORN: "BitPorn",
  BLUTOPIA: "Blutopia",
  BJSHARE: "BJ-Share",
  BRASILTRACKER: "BrasilTracker",
  CAPYBARABR: "CapybaraBR",
  CINEMAZ: "CinemaZ",
  CINEMATIK: "Cinematik",
  CURUPIRA: "Curupira",
  CZTEAM: "CZTeam",
  DARKPEERS: "DarkPeers",
  DESITORRENTS: "DesiTorrents",
  DIGITALCORE: "DigitalCore",
  DIRTYBYTES: "DirtyBytes",
  DREADVAULT: "DreadVault",
  DRUNKENSLUG: "DrunkenSlug",
  EMUWAREZ: "eMuwarez",
  EXOTICAZ: "ExoticaZ",
  FILEIPLAY: "FileIPlay",
  FILELIST: "FileList",
  FLOOD: "Flood",
  FUNFILE: "FunFile",
  GREATPOSTERWALL: "Great Poster Wall",
  HAPPYFAPPY: "HappyFappy",
  HAWKEUNO: "hawke-uno",
  HDBITS: "HDBits",
  HDSPACE: "HD-Space",
  HDTORRENTS: "HD-Torrents",
  HOMIEHELPDESK: "HomieHelpDesk",
  IMMORTALSEED: "ImmortalSeed",
  INFINITYHD: "InfinityHD",
  ITATORRENTS: "ItaTorrents",
  IPTORRENTS: "IPTorrents",
  LASTDIGITALUNDERGROUND: "LastDigitalUnderground",
  KUFIRC: "Kufirc",
  LAJIDUI: "lajidui",
  LEMONHD: "LemonHD",
  LATTEAM: "Lat-Team",
  LOCADORA: "Locadora",
  LONGPT: "LongPT",
  LST: "LST",
  LUMINARR: "Luminarr",
  MAKINGOFF: "MakingOff",
  MIDNIGHTSCENE: "MidnightScene",
  MTEAM: "M-Team",
  NEBULANCE: "Nebulance",
  NIGHTBLOOM: "Nightbloom",
  NORDICQUALITY: "NordicQuality",
  NZBGEEK: "NZBGeek",
  OLDTOONSWORLD: "OldToonsWorld",
  ONLYENCODES: "OnlyEncodes+",
  PASSTHEPOPCORN: "PassThePopcorn",
  PEERGARDEN: "PeerGarden",
  POLISHTORRENT: "Polish Torrent",
  PORTUGAS: "Portugas",
  PRIVATEHD: "PrivateHD",
  PTCAFE: "PTCafe",
  PTERCLUB: "PTerClub",
  PTFANS: "PTFans",
  PTGTK: "PT GTK",
  PTSKIT: "PTSKIT",
  PTZONE: "PTZone",
  QINGWA: "QingWa",
  RACING4EVERYONE: "Racing4Everyone",
  RAILGUNPT: "RailgunPT",
  RASTASTUGAN: "Rastastugan",
  REELFLIX: "ReelFLiX",
  RETROFLIX: "RetroFlix",
  RETROMOVIESCLUB: "Retro Movies Club",
  RETROTOON: "RetroToon World",
  ROCKETHD: "RocketHD",
  SAMARITANO: "Samaritano",
  SEEDCORE: "SeedCore",
  SEEDPOOL: "seedpool",
  SHADOW: "Shadow",
  SHAREISLAND: "ShareIsland",
  SIMURG: "Simurg",
  SKIPTHECOMMERCIALS: "SkipTheCommercials",
  SPEEDAPP: "SpeedApp",
  SWARMAZON: "Swarmazon",
  THELEACHZONE: "The Leach Zone",
  THEOLDSCHOOL: "The Old School",
  TOTHEGLORY: "ToTheGlory",
  TORRENTHR: "TorrentHR",
  TORRENTEROS: "Torrenteros",
  TORRENTHAVEN: "TorrentHaven",
  TORRENTLEECH: "TorrentLeech",
  TVCHAOSUK: "TV Chaos UK",
  ULCX: "ULCX",
  SUIO: "Suio",
  UTOPIA: "UTOPIA",
  VULTU: "vultu",
  XINGYUNGEPT: "XingyungePT",
  YUSCENE: "YUSCENE",
  ZENITH: "Zenith",
  ZMPT: "ZmPT",
  "1PTBA": "1PTBA",
};

const getTrackerDisplayName = (acronym) => {
  return trackerNameMap[acronym.toUpperCase()] || acronym;
};

const getImageHostForApiKey = (key) => {
  if (!key) {
    return null;
  }
  const normalizedKey = String(key);
  for (const [host, keys] of Object.entries(imageHostApiKeys)) {
    if (keys.includes(normalizedKey)) {
      return host;
    }
  }
  return null;
};

const getImageHostOptions = (item, allHosts) => {
  if (!item || !item.key || !item.key.startsWith("img_host_")) {
    return [];
  }
  const currentValue = String(item.value || "")
    .trim()
    .toLowerCase();
  if (!allHosts.length) {
    return currentValue ? [currentValue] : [];
  }
  const options = Array.from(
    new Set(
      allHosts.map((host) => String(host).trim().toLowerCase()).filter(Boolean),
    ),
  );
  if (currentValue && !options.includes(currentValue)) {
    options.push(currentValue);
  }
  return options;
};

const getAvailableTrackers = (item) => {
  if (!item || !item.help || !item.help.length) {
    return [];
  }
  const helpLine = item.help.find((line) =>
    line.toLowerCase().includes("available tracker"),
  );
  if (!helpLine) {
    return [];
  }
  const parts = helpLine.split(":");
  if (parts.length < 2) {
    return [];
  }
  return parts[1]
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
};

const statusClassFor = (type, isDarkMode) => {
  if (type === "success") {
    return isDarkMode ? "text-green-400" : "text-green-600";
  }
  if (type === "error") {
    return isDarkMode ? "text-red-400" : "text-red-500";
  }
  if (type === "warn") {
    return isDarkMode ? "text-yellow-400" : "text-yellow-600";
  }
  return isDarkMode ? "text-gray-400" : "text-gray-500";
};

// NumberInput component - styled number input using browser's built-in controls
const NumberInput = ({
  id,
  inputLabel,
  value,
  onChange,
  min = 0,
  max = 100,
  step = 1,
  rejectOutOfRange = false,
  className = "",
  isDarkMode = false,
}) => {
  const normalizedValue =
    value === null || value === undefined || value === "" ? min : value;
  const [draftValue, setDraftValue] = useState(String(normalizedValue));
  const isEditing = useRef(false);
  const cancelCommit = useRef(false);

  useEffect(() => {
    if (!isEditing.current) {
      setDraftValue(String(normalizedValue));
    }
  }, [normalizedValue]);

  const handleInputChange = (e) => {
    setDraftValue(e.target.value);
  };

  const commitDraftValue = () => {
    isEditing.current = false;
    if (cancelCommit.current) {
      cancelCommit.current = false;
      setDraftValue(String(normalizedValue));
      return;
    }
    const numValue = Number(draftValue);
    if (
      draftValue.trim() === "" ||
      !Number.isFinite(numValue) ||
      (rejectOutOfRange && (numValue < min || numValue > max))
    ) {
      setDraftValue(String(normalizedValue));
      return;
    }
    const nextValue = Math.max(min, Math.min(max, numValue));
    setDraftValue(String(nextValue));
    onChange(nextValue);
  };

  const inputClass = isDarkMode
    ? "px-3 py-2 border border-gray-700 bg-gray-900 text-gray-100 rounded-md"
    : "px-3 py-2 border border-gray-300 bg-white text-gray-800 rounded-md";

  return (
    <input
      type="number"
      id={id}
      aria-label={inputLabel}
      value={draftValue}
      onChange={handleInputChange}
      onFocus={() => {
        isEditing.current = true;
        cancelCommit.current = false;
      }}
      onBlur={commitDraftValue}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.currentTarget.blur();
        } else if (event.key === "Escape") {
          cancelCommit.current = true;
          event.currentTarget.blur();
        }
      }}
      min={min}
      max={max}
      step={step}
      className={`${inputClass} ${className}`}
      style={{ width: "100px" }}
    />
  );
};

// SelectDropdown component - styled select dropdown for categorical options
const SelectDropdown = ({
  id,
  value,
  onChange,
  options = [],
  className = "",
  isDarkMode = false,
}) => {
  const currentValue =
    value === null || value === undefined ? "" : String(value);

  const handleSelectChange = (e) => {
    onChange(e.target.value);
  };

  const selectClass = isDarkMode
    ? "w-full px-3 py-2 border border-gray-700 bg-gray-900 text-gray-100 rounded-md"
    : "w-full px-3 py-2 border border-gray-300 bg-white text-gray-800 rounded-md";

  return (
    <select
      id={id}
      value={currentValue}
      onChange={handleSelectChange}
      className={`${selectClass} ${className}`}
    >
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  );
};

// ISO 639-1 options from pycountry 24.6.1, including English display names.
const LOGO_LANGUAGE_OPTIONS = [
  { value: "", label: "Default (English)" },
  { value: "ab", label: "Abkhazian (ab)" },
  { value: "aa", label: "Afar (aa)" },
  { value: "af", label: "Afrikaans (af)" },
  { value: "ak", label: "Akan (ak)" },
  { value: "sq", label: "Albanian (sq)" },
  { value: "am", label: "Amharic (am)" },
  { value: "ar", label: "Arabic (ar)" },
  { value: "an", label: "Aragonese (an)" },
  { value: "hy", label: "Armenian (hy)" },
  { value: "as", label: "Assamese (as)" },
  { value: "av", label: "Avaric (av)" },
  { value: "ae", label: "Avestan (ae)" },
  { value: "ay", label: "Aymara (ay)" },
  { value: "az", label: "Azerbaijani (az)" },
  { value: "bm", label: "Bambara (bm)" },
  { value: "ba", label: "Bashkir (ba)" },
  { value: "eu", label: "Basque (eu)" },
  { value: "be", label: "Belarusian (be)" },
  { value: "bn", label: "Bangla (bn)" },
  { value: "bi", label: "Bislama (bi)" },
  { value: "bs", label: "Bosnian (bs)" },
  { value: "br", label: "Breton (br)" },
  { value: "bg", label: "Bulgarian (bg)" },
  { value: "my", label: "Burmese (my)" },
  { value: "ca", label: "Catalan (ca)" },
  { value: "ch", label: "Chamorro (ch)" },
  { value: "ce", label: "Chechen (ce)" },
  { value: "zh", label: "Chinese (zh)" },
  { value: "cu", label: "Church Slavic (cu)" },
  { value: "cv", label: "Chuvash (cv)" },
  { value: "kw", label: "Cornish (kw)" },
  { value: "co", label: "Corsican (co)" },
  { value: "cr", label: "Cree (cr)" },
  { value: "hr", label: "Croatian (hr)" },
  { value: "cs", label: "Czech (cs)" },
  { value: "da", label: "Danish (da)" },
  { value: "dv", label: "Dhivehi (dv)" },
  { value: "nl", label: "Dutch (nl)" },
  { value: "dz", label: "Dzongkha (dz)" },
  { value: "en", label: "English (en)" },
  { value: "eo", label: "Esperanto (eo)" },
  { value: "et", label: "Estonian (et)" },
  { value: "ee", label: "Ewe (ee)" },
  { value: "fo", label: "Faroese (fo)" },
  { value: "fj", label: "Fijian (fj)" },
  { value: "fi", label: "Finnish (fi)" },
  { value: "fr", label: "French (fr)" },
  { value: "ff", label: "Fulah (ff)" },
  { value: "gl", label: "Galician (gl)" },
  { value: "lg", label: "Ganda (lg)" },
  { value: "ka", label: "Georgian (ka)" },
  { value: "de", label: "German (de)" },
  { value: "gn", label: "Guarani (gn)" },
  { value: "gu", label: "Gujarati (gu)" },
  { value: "ht", label: "Haitian (ht)" },
  { value: "ha", label: "Hausa (ha)" },
  { value: "he", label: "Hebrew (he)" },
  { value: "hz", label: "Herero (hz)" },
  { value: "hi", label: "Hindi (hi)" },
  { value: "ho", label: "Hiri Motu (ho)" },
  { value: "hu", label: "Hungarian (hu)" },
  { value: "is", label: "Icelandic (is)" },
  { value: "io", label: "Ido (io)" },
  { value: "ig", label: "Igbo (ig)" },
  { value: "id", label: "Indonesian (id)" },
  {
    value: "ia",
    label: "Interlingua (International Auxiliary Language Association) (ia)",
  },
  { value: "ie", label: "Interlingue (ie)" },
  { value: "iu", label: "Inuktitut (iu)" },
  { value: "ik", label: "Inupiaq (ik)" },
  { value: "ga", label: "Irish (ga)" },
  { value: "it", label: "Italian (it)" },
  { value: "ja", label: "Japanese (ja)" },
  { value: "jv", label: "Javanese (jv)" },
  { value: "kl", label: "Kalaallisut (kl)" },
  { value: "kn", label: "Kannada (kn)" },
  { value: "kr", label: "Kanuri (kr)" },
  { value: "ks", label: "Kashmiri (ks)" },
  { value: "kk", label: "Kazakh (kk)" },
  { value: "km", label: "Khmer (km)" },
  { value: "ki", label: "Kikuyu (ki)" },
  { value: "rw", label: "Kinyarwanda (rw)" },
  { value: "ky", label: "Kirghiz (ky)" },
  { value: "kv", label: "Komi (kv)" },
  { value: "kg", label: "Kongo (kg)" },
  { value: "ko", label: "Korean (ko)" },
  { value: "kj", label: "Kuanyama (kj)" },
  { value: "ku", label: "Kurdish (ku)" },
  { value: "lo", label: "Lao (lo)" },
  { value: "la", label: "Latin (la)" },
  { value: "lv", label: "Latvian (lv)" },
  { value: "li", label: "Limburgan (li)" },
  { value: "ln", label: "Lingala (ln)" },
  { value: "lt", label: "Lithuanian (lt)" },
  { value: "lu", label: "Luba-Katanga (lu)" },
  { value: "lb", label: "Luxembourgish (lb)" },
  { value: "mk", label: "Macedonian (mk)" },
  { value: "mg", label: "Malagasy (mg)" },
  { value: "ms", label: "Malay (macrolanguage) (ms)" },
  { value: "ml", label: "Malayalam (ml)" },
  { value: "mt", label: "Maltese (mt)" },
  { value: "gv", label: "Manx (gv)" },
  { value: "mi", label: "Maori (mi)" },
  { value: "mr", label: "Marathi (mr)" },
  { value: "mh", label: "Marshallese (mh)" },
  { value: "el", label: "Modern Greek (1453-) (el)" },
  { value: "mn", label: "Mongolian (mn)" },
  { value: "na", label: "Nauru (na)" },
  { value: "nv", label: "Navajo (nv)" },
  { value: "ng", label: "Ndonga (ng)" },
  { value: "ne", label: "Nepali (macrolanguage) (ne)" },
  { value: "nd", label: "North Ndebele (nd)" },
  { value: "se", label: "Northern Sami (se)" },
  { value: "no", label: "Norwegian (no)" },
  { value: "nb", label: "Norwegian Bokmål (nb)" },
  { value: "nn", label: "Norwegian Nynorsk (nn)" },
  { value: "ny", label: "Nyanja (ny)" },
  { value: "oc", label: "Occitan (post 1500) (oc)" },
  { value: "oj", label: "Ojibwa (oj)" },
  { value: "or", label: "Oriya (macrolanguage) (or)" },
  { value: "om", label: "Oromo (om)" },
  { value: "os", label: "Ossetian (os)" },
  { value: "pi", label: "Pali (pi)" },
  { value: "pa", label: "Panjabi (pa)" },
  { value: "fa", label: "Persian (fa)" },
  { value: "pl", label: "Polish (pl)" },
  { value: "pt", label: "Portuguese (pt)" },
  { value: "ps", label: "Pushto (ps)" },
  { value: "qu", label: "Quechua (qu)" },
  { value: "ro", label: "Romanian (ro)" },
  { value: "rm", label: "Romansh (rm)" },
  { value: "rn", label: "Rundi (rn)" },
  { value: "ru", label: "Russian (ru)" },
  { value: "sm", label: "Samoan (sm)" },
  { value: "sg", label: "Sango (sg)" },
  { value: "sa", label: "Sanskrit (sa)" },
  { value: "sc", label: "Sardinian (sc)" },
  { value: "gd", label: "Scottish Gaelic (gd)" },
  { value: "sr", label: "Serbian (sr)" },
  { value: "sh", label: "Serbo-Croatian (sh)" },
  { value: "sn", label: "Shona (sn)" },
  { value: "ii", label: "Sichuan Yi (ii)" },
  { value: "sd", label: "Sindhi (sd)" },
  { value: "si", label: "Sinhala (si)" },
  { value: "sk", label: "Slovak (sk)" },
  { value: "sl", label: "Slovenian (sl)" },
  { value: "so", label: "Somali (so)" },
  { value: "nr", label: "South Ndebele (nr)" },
  { value: "st", label: "Southern Sotho (st)" },
  { value: "es", label: "Spanish (es)" },
  { value: "su", label: "Sundanese (su)" },
  { value: "sw", label: "Swahili (macrolanguage) (sw)" },
  { value: "ss", label: "Swati (ss)" },
  { value: "sv", label: "Swedish (sv)" },
  { value: "tl", label: "Tagalog (tl)" },
  { value: "ty", label: "Tahitian (ty)" },
  { value: "tg", label: "Tajik (tg)" },
  { value: "ta", label: "Tamil (ta)" },
  { value: "tt", label: "Tatar (tt)" },
  { value: "te", label: "Telugu (te)" },
  { value: "th", label: "Thai (th)" },
  { value: "bo", label: "Tibetan (bo)" },
  { value: "ti", label: "Tigrinya (ti)" },
  { value: "to", label: "Tonga (Tonga Islands) (to)" },
  { value: "ts", label: "Tsonga (ts)" },
  { value: "tn", label: "Tswana (tn)" },
  { value: "tr", label: "Turkish (tr)" },
  { value: "tk", label: "Turkmen (tk)" },
  { value: "tw", label: "Twi (tw)" },
  { value: "ug", label: "Uighur (ug)" },
  { value: "uk", label: "Ukrainian (uk)" },
  { value: "ur", label: "Urdu (ur)" },
  { value: "uz", label: "Uzbek (uz)" },
  { value: "ve", label: "Venda (ve)" },
  { value: "vi", label: "Vietnamese (vi)" },
  { value: "vo", label: "Volapük (vo)" },
  { value: "wa", label: "Walloon (wa)" },
  { value: "cy", label: "Welsh (cy)" },
  { value: "fy", label: "Western Frisian (fy)" },
  { value: "wo", label: "Wolof (wo)" },
  { value: "xh", label: "Xhosa (xh)" },
  { value: "yi", label: "Yiddish (yi)" },
  { value: "yo", label: "Yoruba (yo)" },
  { value: "za", label: "Zhuang (za)" },
  { value: "zu", label: "Zulu (zu)" },
];

/** Search language names and codes without changing the value until selection. */
function LogoLanguageSelect({ id, value, onChange }) {
  const [isOpen, setIsOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const [menuPosition, setMenuPosition] = useState(null);
  const inputRef = useRef(null);
  const optionsRef = useRef(null);
  const currentValue = value == null ? "" : String(value);
  const options = LOGO_LANGUAGE_OPTIONS.some(
    (option) => option.value === currentValue,
  )
    ? LOGO_LANGUAGE_OPTIONS
    : [
        ...LOGO_LANGUAGE_OPTIONS,
        { value: currentValue, label: `Existing value: ${currentValue}` },
      ];
  const selectedLabel = options.find(
    (option) => option.value === currentValue,
  ).label;
  const search = query.trim().toLowerCase();
  const filteredOptions = options
    .filter((option) => option.label.toLowerCase().includes(search))
    .sort((a, b) => Number(b.value === search) - Number(a.value === search));
  const listId = `${id}--options`;
  const menuIsPositioned = menuPosition !== null;

  React.useLayoutEffect(() => {
    if (!isOpen) return undefined;
    const positionMenu = () => {
      const bounds = inputRef.current.getBoundingClientRect();
      const viewportHeight = document.documentElement.clientHeight;
      const spaceBelow = viewportHeight - bounds.bottom - 8;
      const spaceAbove = bounds.top - 8;
      const above = spaceBelow < Math.min(240, spaceAbove);
      setMenuPosition({
        left: bounds.left,
        width: bounds.width,
        maxHeight: Math.min(240, Math.max(0, above ? spaceAbove : spaceBelow)),
        ...(above
          ? { bottom: viewportHeight - bounds.top + 4 }
          : { top: bounds.bottom + 4 }),
      });
    };
    positionMenu();
    window.addEventListener("resize", positionMenu);
    document.addEventListener("scroll", positionMenu, true);
    return () => {
      window.removeEventListener("resize", positionMenu);
      document.removeEventListener("scroll", positionMenu, true);
    };
  }, [isOpen]);

  React.useLayoutEffect(() => {
    if (!isOpen) return undefined;
    const frame = window.requestAnimationFrame(() => {
      const option = optionsRef.current?.children[activeIndex];
      const menu = optionsRef.current?.parentElement;
      if (!option || !menu) return;
      const top = option.offsetTop;
      const bottom = top + option.offsetHeight;
      if (top < menu.scrollTop) {
        menu.scrollTop = top;
      } else if (bottom > menu.scrollTop + menu.clientHeight) {
        menu.scrollTop = bottom - menu.clientHeight;
      }
    });
    return () => window.cancelAnimationFrame(frame);
  }, [isOpen, activeIndex, query, menuIsPositioned]);

  const openOptions = () => {
    setQuery("");
    setActiveIndex(
      Math.max(
        0,
        options.findIndex((option) => option.value === currentValue),
      ),
    );
    setIsOpen(true);
  };

  const chooseOption = (option) => {
    onChange(option.value);
    setIsOpen(false);
    setQuery("");
  };

  return (
    <div className={`relative ${isOpen ? "z-30" : ""}`}>
      <div className="relative">
        <input
          ref={inputRef}
          id={id}
          type="text"
          role="combobox"
          autoComplete="off"
          spellCheck={false}
          aria-autocomplete="list"
          aria-expanded={isOpen}
          aria-controls={isOpen ? listId : undefined}
          aria-activedescendant={
            isOpen && filteredOptions[activeIndex]
              ? `${listId}--${activeIndex}`
              : undefined
          }
          value={isOpen ? query : selectedLabel}
          placeholder="Search languages or codes…"
          className="ua-config-input w-full rounded-md border py-2 pl-3 pr-10"
          onFocus={openOptions}
          onClick={() => {
            if (!isOpen) openOptions();
          }}
          onBlur={() => setIsOpen(false)}
          onChange={(event) => {
            setQuery(event.target.value);
            setActiveIndex(0);
            setIsOpen(true);
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              if (!isOpen) {
                openOptions();
              } else {
                setActiveIndex((index) =>
                  Math.max(
                    0,
                    Math.min(
                      filteredOptions.length - 1,
                      index + (event.key === "ArrowDown" ? 1 : -1),
                    ),
                  ),
                );
              }
            } else if (event.key === "Enter" && isOpen) {
              event.preventDefault();
              if (filteredOptions[activeIndex]) {
                chooseOption(filteredOptions[activeIndex]);
              }
            } else if (event.key === "Escape" && isOpen) {
              event.preventDefault();
              event.stopPropagation();
              setIsOpen(false);
            }
          }}
        />
        <button
          type="button"
          tabIndex={-1}
          aria-label={isOpen ? "Close logo languages" : "Show logo languages"}
          className="ua-config-service-action absolute inset-y-0 right-0 flex w-10 items-center justify-center"
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => {
            if (isOpen) {
              setIsOpen(false);
            } else {
              inputRef.current?.focus();
              openOptions();
            }
          }}
        >
          <LucideIcon
            name={isOpen ? "chevron-up" : "chevron-down"}
            className="h-4 w-4"
          />
        </button>
      </div>
      {isOpen &&
        menuPosition &&
        ReactDOM.createPortal(
          <div
            style={menuPosition}
            className="ua-config-multiselect-menu fixed z-50 overflow-auto rounded-lg border shadow-lg"
          >
            <div
              id={listId}
              ref={optionsRef}
              role="listbox"
              aria-label="Logo languages"
            >
              {filteredOptions.map((option, index) => (
                <div
                  key={option.value}
                  id={`${listId}--${index}`}
                  role="option"
                  aria-selected={index === activeIndex}
                  data-selected={index === activeIndex ? "true" : "false"}
                  className="ua-config-multiselect-option cursor-pointer break-words px-3 py-2 text-sm"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => chooseOption(option)}
                >
                  {option.label}
                </div>
              ))}
            </div>
            {filteredOptions.length === 0 && (
              <p
                role="status"
                className="ua-config-service-description px-3 py-2 text-sm"
              >
                No matching languages
              </p>
            )}
          </div>,
          inputRef.current.closest(".ua-config-page"),
        )}
    </div>
  );
}

function StringListEditor({
  value,
  placeholder,
  addLabel,
  emptyText,
  itemLabel = "item",
  onBrowse,
  onChange,
}) {
  const normalizeValues = (rawValue) =>
    (Array.isArray(rawValue) ? rawValue : [])
      .map((entry) => String(entry ?? ""))
      .filter((entry, index, entries) => entry !== "" || entries.length === 1);
  const [values, setValues] = useState(() => normalizeValues(value));

  useEffect(() => {
    setValues(normalizeValues(value));
  }, [value]);

  const updateValues = (nextValues) => {
    setValues(nextValues);
    onChange(nextValues);
  };

  return (
    <div className="space-y-2">
      {values.length === 0 && emptyText && (
        <p className="text-sm opacity-70">{emptyText}</p>
      )}
      {values.map((entry, index) => (
        <div
          key={index}
          className="flex flex-col gap-2 sm:flex-row sm:items-center"
        >
          <input
            type="text"
            value={entry}
            placeholder={placeholder}
            aria-label={`${itemLabel} ${index + 1}`}
            className="ua-config-input w-full rounded-lg border px-3 py-2"
            onChange={(event) => {
              const nextValues = [...values];
              nextValues[index] = event.target.value;
              updateValues(nextValues);
            }}
          />
          {onBrowse && (
            <button
              type="button"
              className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-sm font-semibold"
              onClick={async () => {
                const selectedPath = await onBrowse();
                if (!selectedPath) return;
                const nextValues = [...values];
                nextValues[index] = selectedPath;
                updateValues(nextValues);
              }}
            >
              Browse
            </button>
          )}
          <button
            type="button"
            className="shrink-0 rounded-lg border border-red-500/40 px-3 py-2 text-sm font-semibold text-red-500 hover:bg-red-500/10"
            onClick={() =>
              updateValues(
                values.filter((_value, valueIndex) => valueIndex !== index),
              )
            }
            aria-label={`Remove ${itemLabel.toLowerCase()} ${entry.trim() || index + 1}`}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold"
        onClick={() => updateValues([...values, ""])}
      >
        + {addLabel}
      </button>
    </div>
  );
}

function TagListEditor({
  value,
  placeholder,
  addAnotherPlaceholder,
  entryLabel,
  uppercaseNewEntries = false,
  onChange,
}) {
  const normalizeEntries = (rawValue) => {
    let parsedValue = rawValue;
    if (typeof parsedValue === "string") {
      try {
        parsedValue = JSON.parse(parsedValue);
      } catch (error) {
        parsedValue = parsedValue.split(/[\s,]+/);
      }
      if (typeof parsedValue === "string") {
        parsedValue = parsedValue.split(/[\s,]+/);
      }
    }
    const seen = new Set();
    return (Array.isArray(parsedValue) ? parsedValue : [])
      .map((entry) => String(entry ?? "").trim())
      .filter((entry) => {
        const normalizedEntry = entry.toLowerCase();
        if (!entry || seen.has(normalizedEntry)) return false;
        seen.add(normalizedEntry);
        return true;
      });
  };
  const [entries, setEntries] = useState(() => normalizeEntries(value));
  const [draft, setDraft] = useState("");
  const inputRef = useRef(null);

  useEffect(() => {
    setEntries(normalizeEntries(value));
    setDraft("");
  }, [value]);

  const updateEntries = (nextEntries) => {
    setEntries(nextEntries);
    onChange(nextEntries);
  };

  const commitDraft = () => {
    const candidates = draft
      .split(/[\s,]+/)
      .map((entry) => entry.trim())
      .filter(Boolean);
    if (candidates.length === 0) {
      setDraft("");
      return;
    }
    const seen = new Set(entries.map((entry) => entry.toLowerCase()));
    const nextEntries = [...entries];
    candidates.forEach((candidate) => {
      const entry = uppercaseNewEntries ? candidate.toUpperCase() : candidate;
      const normalizedEntry = entry.toLowerCase();
      if (seen.has(normalizedEntry)) return;
      seen.add(normalizedEntry);
      nextEntries.push(entry);
    });
    if (nextEntries.length !== entries.length) updateEntries(nextEntries);
    setDraft("");
  };

  const removeEntry = (entryToRemove) => {
    updateEntries(entries.filter((entry) => entry !== entryToRemove));
  };

  return (
    <div
      className="ua-config-tag-field flex min-h-10 w-full cursor-text flex-wrap items-center gap-1.5 rounded-lg border px-2 py-1.5"
      onClick={() => inputRef.current?.focus()}
    >
      {entries.map((entry) => (
        <span
          key={entry.toLowerCase()}
          className="ua-config-list-tag inline-flex max-w-full items-center gap-1 rounded-md border px-2 py-1 text-xs font-semibold"
        >
          <span className="truncate">{entry}</span>
          <button
            type="button"
            className="ua-config-list-tag-remove inline-flex h-4 w-4 shrink-0 items-center justify-center rounded"
            aria-label={`Remove ${entryLabel} ${entry}`}
            onMouseDown={(event) => event.preventDefault()}
            onClick={(event) => {
              event.stopPropagation();
              removeEntry(entry);
            }}
          >
            <LucideIcon name="x" className="h-3 w-3" />
          </button>
        </span>
      ))}
      <input
        ref={inputRef}
        type="text"
        value={draft}
        placeholder={entries.length === 0 ? placeholder : addAnotherPlaceholder}
        aria-label={`Add ${entryLabel}`}
        className="ua-config-tag-input min-w-32 flex-1 border-0 bg-transparent px-1 py-1 text-sm outline-none"
        onChange={(event) => setDraft(event.target.value)}
        onBlur={commitDraft}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " " || event.key === ",") {
            event.preventDefault();
            commitDraft();
          } else if (
            event.key === "Backspace" &&
            !draft &&
            entries.length > 0
          ) {
            event.preventDefault();
            removeEntry(entries[entries.length - 1]);
          }
        }}
      />
    </div>
  );
}

function PathMappingEditor({
  localItem,
  remoteItem,
  pathParts,
  onBrowseFolder,
  onValueChange,
}) {
  const createRows = (localValue, remoteValue) => {
    const localPaths = Array.isArray(localValue) ? localValue : [];
    const remotePaths = Array.isArray(remoteValue) ? remoteValue : [];
    const rowCount = Math.max(localPaths.length, remotePaths.length, 1);
    return Array.from({ length: rowCount }, (_value, index) => ({
      local: String(localPaths[index] ?? ""),
      remote: String(remotePaths[index] ?? ""),
    }));
  };
  const [rows, setRows] = useState(() =>
    createRows(localItem.value, remoteItem.value),
  );

  useEffect(() => {
    setRows(createRows(localItem.value, remoteItem.value));
  }, [localItem.value, remoteItem.value]);

  const localPathKey = [...pathParts, localItem.key].join("/");
  const remotePathKey = [...pathParts, remoteItem.key].join("/");
  useEffect(() => {
    const resetPath = (event) => {
      const resetPathKey = String(event.detail?.pathKey || "");
      if (resetPathKey === localPathKey) {
        setRows((currentRows) =>
          createRows(
            localItem.value,
            currentRows.map((row) => row.remote),
          ),
        );
      } else if (resetPathKey === remotePathKey) {
        setRows((currentRows) =>
          createRows(
            currentRows.map((row) => row.local),
            remoteItem.value,
          ),
        );
      }
    };
    window.addEventListener(CONFIG_FIELD_RESET_EVENT, resetPath);
    return () =>
      window.removeEventListener(CONFIG_FIELD_RESET_EVENT, resetPath);
  }, [localItem.value, localPathKey, remoteItem.value, remotePathKey]);

  const commitRows = (nextRows) => {
    setRows(nextRows);
    onValueChange(
      [...pathParts, localItem.key],
      JSON.stringify(nextRows.map((row) => row.local)),
      {
        originalValue: JSON.stringify(localItem.value),
        isSensitive: false,
        isRedacted: false,
        readOnly: false,
      },
    );
    onValueChange(
      [...pathParts, remoteItem.key],
      JSON.stringify(nextRows.map((row) => row.remote)),
      {
        originalValue: JSON.stringify(remoteItem.value),
        isSensitive: false,
        isRedacted: false,
        readOnly: false,
      },
    );
  };

  return (
    <div className="space-y-3">
      <div className="hidden grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] gap-3 text-sm font-medium md:grid">
        <span>Local Path</span>
        <span>Remote Path</span>
        <span className="w-20"></span>
      </div>
      {rows.map((row, index) => (
        <div
          key={index}
          className="grid grid-cols-1 items-end gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"
        >
          <div className="space-y-1 md:space-y-0">
            <span className="text-xs font-medium md:hidden">Local Path</span>
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={row.local}
                placeholder="Local path"
                className="ua-config-input w-full rounded-lg border px-3 py-2"
                onChange={(event) => {
                  const nextRows = rows.map((currentRow, rowIndex) =>
                    rowIndex === index
                      ? { ...currentRow, local: event.target.value }
                      : currentRow,
                  );
                  commitRows(nextRows);
                }}
              />
              {onBrowseFolder && (
                <button
                  type="button"
                  className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-sm font-semibold"
                  onClick={async () => {
                    const selectedPath = await onBrowseFolder("Local Path");
                    if (!selectedPath) return;
                    const nextRows = rows.map((currentRow, rowIndex) =>
                      rowIndex === index
                        ? { ...currentRow, local: selectedPath }
                        : currentRow,
                    );
                    commitRows(nextRows);
                  }}
                >
                  Browse
                </button>
              )}
            </div>
          </div>
          <label className="space-y-1 md:space-y-0">
            <span className="text-xs font-medium md:hidden">Remote Path</span>
            <input
              type="text"
              value={row.remote}
              placeholder="Remote or container path"
              className="ua-config-input w-full rounded-lg border px-3 py-2"
              onChange={(event) => {
                const nextRows = rows.map((currentRow, rowIndex) =>
                  rowIndex === index
                    ? { ...currentRow, remote: event.target.value }
                    : currentRow,
                );
                commitRows(nextRows);
              }}
            />
          </label>
          <button
            type="button"
            className="rounded-lg border border-red-500/40 px-3 py-2 text-sm font-semibold text-red-500 hover:bg-red-500/10"
            onClick={() =>
              commitRows(
                rows.length === 1
                  ? [{ local: "", remote: "" }]
                  : rows.filter((_row, rowIndex) => rowIndex !== index),
              )
            }
          >
            Remove
          </button>
        </div>
      ))}
      <button
        type="button"
        className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold"
        onClick={() => commitRows([...rows, { local: "", remote: "" }])}
      >
        + Add Path Mapping
      </button>
    </div>
  );
}

function ConfigLeaf(props) {
  const [resetVersion, setResetVersion] = useState(0);
  const pathKey = [...props.pathParts, props.item.key].join("/");

  useEffect(() => {
    const resetField = (event) => {
      if (String(event.detail?.pathKey) === pathKey) {
        setResetVersion((version) => version + 1);
      }
    };
    window.addEventListener(CONFIG_FIELD_RESET_EVENT, resetField);
    return () =>
      window.removeEventListener(CONFIG_FIELD_RESET_EVENT, resetField);
  }, [pathKey]);

  return (
    <div className="contents" data-config-path={pathKey}>
      <ConfigLeafEditor key={resetVersion} {...props} />
    </div>
  );
}

function ExternalToolStatus({ status }) {
  const hasDetails = Boolean(
    status.message || status.path || status.source || status.version,
  );
  const shouldAutoExpand = ["warning", "danger"].includes(status.tone);
  const statusIdentity = [
    status.state,
    status.tone,
    status.path,
    status.message,
  ].join(":");
  const [isOpen, setIsOpen] = useState(shouldAutoExpand);

  useEffect(() => {
    setIsOpen(shouldAutoExpand);
  }, [statusIdentity, shouldAutoExpand]);

  return (
    <details
      className="ua-external-tool-status rounded-lg border px-2.5 py-1.5 text-xs"
      data-tone={status.tone || "neutral"}
      open={isOpen}
      onToggle={(event) => setIsOpen(event.currentTarget.open)}
    >
      <summary className="flex cursor-pointer list-none items-center gap-2 font-semibold">
        <span
          className="ua-external-tool-status-dot"
          data-tone={status.tone || "neutral"}
          aria-hidden="true"
        />
        <span>{status.badge || "Checked"}</span>
        {hasDetails && (
          <React.Fragment>
            <span className="ua-external-tool-status-more ml-auto font-medium">
              Details
            </span>
            <span
              className="ua-external-tool-status-chevron"
              aria-hidden="true"
            >
              ▾
            </span>
          </React.Fragment>
        )}
      </summary>
      {hasDetails && (
        <div className="ua-external-tool-status-details mt-2 space-y-1 border-t pt-2 font-normal">
          {status.message && <p>{status.message}</p>}
          {status.source && (
            <p>
              <span className="font-semibold">Source:</span> {status.source}
            </p>
          )}
          {status.version && (
            <p>
              <span className="font-semibold">Version:</span> {status.version}
            </p>
          )}
          {status.path && (
            <p className="break-all">
              <span className="font-semibold">Path:</span> {status.path}
            </p>
          )}
        </div>
      )}
    </details>
  );
}

function ConfigLeafEditor({
  item,
  pathParts,
  isDarkMode,
  fullWidth,
  inlineBooleanLabel,
  labelOverride,
  hideHelp = false,
  hideLabel = false,
  allImageHosts,
  usedImageHosts,
  torrentClients,
  externalToolStatus,
  onBrowseFolder,
  onValueChange,
  inputAction,
  labelStatus,
}) {
  const path = [...pathParts, item.key];
  const fieldId = path.join("--");
  const displayLabel =
    labelOverride || formatConfigFieldLabel(item.key, pathParts);
  const isSuperSeedTrackerField =
    pathParts.includes("TORRENT_CLIENTS") && item.key === "super_seed_trackers";

  const helpBelongsToSection =
    pathParts[0] === "DEFAULT" &&
    ["ffmpeg_path", "upload_order"].includes(item.key);
  const helpBelongsToTorrentClientLinkingNote =
    pathParts.includes("TORRENT_CLIENTS") &&
    ["linking", "allow_fallback", "linked_folder"].includes(item.key);
  const helpBelongsToTorrentClientSearchNote =
    pathParts.includes("TORRENT_CLIENTS") && item.key === "enable_search";
  const helpBelongsToTorrentStorageNote =
    pathParts.includes("TORRENT_CLIENTS") &&
    item.key === "torrent_storage_dir" &&
    Array.isArray(item.help) &&
    item.help.some((line) => /SQLite Mode/i.test(String(line)));
  const helpBelongsToTorrentClientOrganizationNote =
    pathParts.includes("TORRENT_CLIENTS") && item.key === "use_tracker_as_tag";
  const helpBelongsToTorrentClientCrossSeedNote =
    pathParts.includes("TORRENT_CLIENTS") &&
    ["qbit_cross_tag", "qbit_cross_cat", "content_layout"].includes(item.key);
  const helpBelongsToTorrentClientExistingContentNote =
    pathParts.includes("TORRENT_CLIENTS") &&
    item.key === "match_existing_content";
  const hideRedundantImageHostHelp =
    pathParts[0] === "DEFAULT" &&
    (REDUNDANT_IMAGE_HOST_API_HELP_KEYS.has(item.key) ||
      /^img_host_[1-6]$/.test(item.key));
  const helpText =
    !hideHelp &&
    !helpBelongsToSection &&
    !helpBelongsToTorrentClientLinkingNote &&
    !helpBelongsToTorrentClientSearchNote &&
    !helpBelongsToTorrentStorageNote &&
    !helpBelongsToTorrentClientOrganizationNote &&
    !helpBelongsToTorrentClientCrossSeedNote &&
    !helpBelongsToTorrentClientExistingContentNote &&
    !hideRedundantImageHostHelp &&
    !isSuperSeedTrackerField
      ? getConfigHelpText(item, pathParts)
      : "";
  const labelClass = isDarkMode
    ? `${inlineBooleanLabel ? "text-[15px] font-semibold" : "text-sm font-medium"} text-gray-200`
    : `${inlineBooleanLabel ? "text-[15px] font-semibold" : "text-sm font-medium"} text-gray-700`;

  const inputClass = isDarkMode
    ? "w-full px-3 py-2 border border-gray-700 bg-gray-900 text-gray-100 rounded-md"
    : "w-full px-3 py-2 border border-gray-300 bg-white text-gray-800 rounded-md";

  // Check if this is a numeric field that should use NumberInput
  const isNumericField = (key) => {
    // Define which fields should be treated as numeric
    const numericFields = [
      "tracker_pass_checks",
      "mkbrr_threads",
      "ffmpeg_compression",
      "screens",
      "cutoff_screens",
      "max_menu_screens",
      "thumbnail_size",
      "process_limit",
      "threads",
      "multiScreens",
      "pack_thumb_size",
      "charLimit",
      "fileLimit",
      "processLimit",
      "desat",
      "min_successful_image_uploads",
      "overlay_text_size",
      "logo_size",
      "bluray_image_size",
      "bluray_score",
      "bluray_single_score",
      "rehash_cooldown",
      "custom_layout",
      "screens_per_row",
      "webui_unattended_prompt_timeout",
    ];
    return numericFields.includes(key);
  };

  // Check if this is a linking field that should use SelectDropdown
  const isLinkingField = (key, pathParts) => {
    return key === "linking" && pathParts.includes("TORRENT_CLIENTS");
  };
  const isContentLayoutField = (key, pathParts) => {
    return key === "content_layout" && pathParts.includes("TORRENT_CLIENTS");
  };
  const isMatchExistingContentField = (key, pathParts) => {
    return (
      key === "match_existing_content" && pathParts.includes("TORRENT_CLIENTS")
    );
  };
  const torrentClientListFields = new Set([
    "linked_folder",
    "local_path",
    "remote_path",
  ]);
  const isTorrentClientListField =
    pathParts.includes("TORRENT_CLIENTS") &&
    torrentClientListFields.has(item.key) &&
    Array.isArray(item.value);
  const isPersonalReleaseGroupField =
    pathParts.includes("DEFAULT") &&
    item.key === "personal_release_groups" &&
    Array.isArray(item.value);
  const isStringListField = isTorrentClientListField;

  // Hooks for boolean values
  const [checked, setChecked] = useState(Boolean(item.value));

  useEffect(() => {
    if (typeof item.value === "boolean") setChecked(Boolean(item.value));
  }, [item.value]);

  // Hooks for numeric values
  const getDefaultValue = (key) => {
    switch (key) {
      case "webui_unattended_prompt_timeout":
        return 60;
      case "mkbrr_threads":
      case "rehash_cooldown":
        return 0;
      case "multiScreens":
        return 2;
      case "tracker_pass_checks":
      case "screens":
      case "cutoff_screens":
      case "process_limit":
      case "threads":
      case "min_successful_image_uploads":
      case "overlay_text_size":
      case "logo_size":
      case "thumbnail_size":
      case "pack_thumb_size":
      case "charLimit":
      case "fileLimit":
      case "processLimit":
      case "bluray_image_size":
      case "bluray_score":
      case "bluray_single_score":
      case "desat":
        return 10;
      case "screens_per_row":
        return 2;
      case "custom_layout":
        return 1;
      case "ffmpeg_compression":
        return 6;
      default:
        return 1;
    }
  };

  const [numericValue, setNumericValue] = useState(() => {
    if (isNumericField(item.key)) {
      const val = item.value;
      if (val === null || val === undefined || val === "")
        return getDefaultValue(item.key);
      const num = Number(val);
      return isNaN(num) ? getDefaultValue(item.key) : num;
    }
    return 1;
  });

  useEffect(() => {
    if (!isNumericField(item.key)) return;
    const val = item.value;
    if (val === null || val === undefined || val === "") {
      setNumericValue(getDefaultValue(item.key));
    } else {
      const num = Number(val);
      setNumericValue(isNaN(num) ? getDefaultValue(item.key) : num);
    }
  }, [item.value, item.key]);

  // Hooks for select values (always declared to follow Rules of Hooks)
  const [selectedValue, setSelectedValue] = useState(() =>
    item == null || item.value == null ? "" : String(item.value),
  );

  useEffect(() => {
    setSelectedValue(
      item == null || item.value == null ? "" : String(item.value),
    );
  }, [item.value]);

  // Helpers and hooks for `default_trackers` (must run unconditionally to obey Rules of Hooks)
  const normalizeTrackers = (value) =>
    String(value || "")
      .split(",")
      .map((t) => t.trim().toUpperCase())
      .filter(Boolean);

  const [selected, setSelected] = useState(
    () => new Set(normalizeTrackers(item.value)),
  );
  const prevDefaultRef = useRef(normalizeTrackers(item.value).join(", "));

  useEffect(() => {
    setSelected(new Set(normalizeTrackers(item.value)));
  }, [item.value]);

  // Observer: whenever the selected set changes, persist the default_trackers value
  useEffect(() => {
    // Only run this persistence effect for the actual `default_trackers` field.
    if (item.key !== "default_trackers") return;
    const nextValue = Array.from(selected)
      .map((t) => String(t).toUpperCase())
      .join(", ");
    const originalValue = normalizeTrackers(item.value).join(", ");
    if (prevDefaultRef.current === nextValue) return;
    prevDefaultRef.current = nextValue;
    onValueChange(path, nextValue, {
      originalValue,
      isSensitive: false,
      isRedacted: false,
      readOnly: false,
    });
  }, [selected, onValueChange, path, item.value]);

  const toggleTracker = (tracker, checked) => {
    const selections = new Set(selected);
    if (checked) {
      selections.add(tracker.toUpperCase());
    } else {
      selections.delete(tracker.toUpperCase());
    }
    setSelected(selections);
  };

  if (item.key === "logo_language" && pathParts[0] === "DEFAULT") {
    const originalValue = item.value == null ? "" : String(item.value);
    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label htmlFor={fieldId} className={labelClass}>
            {displayLabel}
          </label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`h-4 w-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <LogoLanguageSelect
          id={fieldId}
          value={selectedValue}
          onChange={(nextValue) => {
            setSelectedValue(nextValue);
            onValueChange(path, nextValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
        />
      </div>
    );
  }

  if (isPersonalReleaseGroupField || isSuperSeedTrackerField) {
    const originalValue = JSON.stringify(item.value);
    return (
      <div className={fullWidth ? "space-y-2" : "px-4 py-3"}>
        <div className="mb-2 flex items-center gap-2">
          <div className={labelClass}>{displayLabel}</div>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`h-4 w-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <TagListEditor
          value={item.value}
          placeholder={
            isSuperSeedTrackerField
              ? "Type a tracker acronym and press Enter"
              : "Type a release group and press Enter"
          }
          addAnotherPlaceholder={
            isSuperSeedTrackerField
              ? "Add another tracker"
              : "Add another group"
          }
          entryLabel={
            isSuperSeedTrackerField ? "super-seed tracker" : "release group"
          }
          uppercaseNewEntries={isSuperSeedTrackerField}
          onChange={(nextEntries) =>
            onValueChange(path, JSON.stringify(nextEntries), {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            })
          }
        />
        {isSuperSeedTrackerField && (
          <p className="ua-config-service-description mt-2 text-xs leading-relaxed">
            Use UA tracker acronyms, such as AITHER. qBittorrent enables
            super-seeding for new, non-cross-seed uploads to these trackers.
            Super-seeding is intended for initial seeding servers and is not
            recommended for general use.{" "}
            <a
              href="https://www.bittorrent.org/beps/bep_0016.html"
              target="_blank"
              rel="noreferrer"
              className="ua-config-service-action inline-flex items-center gap-1 font-semibold hover:underline"
            >
              Learn more
              <LucideIcon name="external-link" className="h-3 w-3" />
            </a>
          </p>
        )}
      </div>
    );
  }

  if (isStringListField) {
    const originalValue = JSON.stringify(item.value);
    const placeholders = {
      linked_folder: "Path to linked content",
      local_path: "Local path",
      remote_path: "Remote or container path",
    };
    const addLabels = {
      linked_folder: "Add Linked Folder",
      local_path: "Add Local Path",
      remote_path: "Add Remote Path",
    };
    return (
      <div className={fullWidth ? "space-y-2" : "px-4 py-3"}>
        <div className="mb-2 flex items-center gap-2">
          <div className={labelClass}>{displayLabel}</div>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`h-4 w-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <StringListEditor
          value={item.value}
          placeholder={placeholders[item.key] || "Value"}
          addLabel={addLabels[item.key] || "Add Entry"}
          emptyText=""
          itemLabel="List item"
          onBrowse={
            ["linked_folder", "local_path"].includes(item.key) && onBrowseFolder
              ? () => onBrowseFolder(displayLabel)
              : null
          }
          onChange={(nextValues) => {
            onValueChange(path, JSON.stringify(nextValues), {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
        />
      </div>
    );
  }

  if (
    typeof item.value === "boolean" &&
    !isMatchExistingContentField(item.key, pathParts)
  ) {
    const originalValue = Boolean(item.value);

    return (
      <div
        className={
          fullWidth
            ? inlineBooleanLabel
              ? "flex flex-wrap items-center gap-3"
              : "space-y-2"
            : "grid grid-cols-1 items-start gap-3 px-4 py-3 md:grid-cols-12"
        }
      >
        <div
          className={
            hideLabel ? "sr-only" : fullWidth ? "" : "col-span-1 md:col-span-4"
          }
        >
          <div className="flex items-center gap-2">
            <div className={labelClass}>{displayLabel}</div>
            {helpText && (
              <Tooltip content={helpText}>
                <InfoIcon
                  className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
                />
              </Tooltip>
            )}
          </div>
        </div>
        <div className={fullWidth ? "" : "col-span-1 md:col-span-7"}>
          <div
            className={`flex items-center gap-3${fullWidth ? " ua-config-boolean-control-row" : ""}`}
          >
            <button
              onClick={() => {
                const nextValue = !checked;
                setChecked(nextValue);
                onValueChange(path, nextValue, {
                  originalValue,
                  isSensitive: false,
                  isRedacted: false,
                  readOnly: false,
                });
              }}
              aria-pressed={checked}
              aria-label={`${displayLabel}: ${checked ? "True" : "False"}`}
              className="ua-config-boolean-toggle relative inline-flex h-6 w-11 items-center rounded-full transition-colors"
              data-enabled={checked ? "true" : "false"}
            >
              <span
                className={`ua-config-boolean-knob inline-block h-4 w-4 transform rounded-full transition-transform ${checked ? "translate-x-6" : "translate-x-1"}`}
              />
            </button>
            {!inlineBooleanLabel && (
              <span className={isDarkMode ? "text-gray-200" : "text-gray-700"}>
                {checked ? "True" : "False"}
              </span>
            )}
          </div>
        </div>
        {!fullWidth && <div className="col-span-1 text-right"></div>}
      </div>
    );
  }

  if (isNumericField(item.key)) {
    const originalValue = String(item.value);

    // Define min/max for different fields
    const getFieldLimits = (key) => {
      switch (key) {
        case "webui_unattended_prompt_timeout":
          return {
            min: 0,
            max: Number.MAX_SAFE_INTEGER,
            step: "any",
            rejectOutOfRange: true,
          };
        case "tracker_pass_checks":
          return { min: 1, max: 20, step: 1 };
        case "mkbrr_threads":
          return { min: 0, max: 32, step: 1 };
        case "ffmpeg_compression":
          return { min: 0, max: 9, step: 1 };
        case "screens":
          return { min: 1, max: 50, step: 1 };
        case "cutoff_screens":
          return { min: 1, max: 50, step: 1 };
        case "thumbnail_size":
          return { min: 100, max: 1000, step: 50 };
        case "process_limit":
          return { min: 1, max: 100, step: 1 };
        case "threads":
          return { min: 1, max: 32, step: 1 };
        case "multiScreens":
          return { min: 0, max: 20, step: 1 };
        case "pack_thumb_size":
          return { min: 100, max: 1000, step: 50 };
        case "charLimit":
          return { min: 100, max: 50000, step: 100 };
        case "fileLimit":
          return { min: 1, max: 1000, step: 1 };
        case "processLimit":
          return { min: 1, max: 100, step: 1 };
        case "desat":
          return { min: 0, max: 20, step: 0.1 };
        case "min_successful_image_uploads":
          return { min: 1, max: 10, step: 1 };
        case "overlay_text_size":
          return { min: 1, max: 100, step: 1 };
        case "logo_size":
          return { min: 100, max: 1000, step: 50 };
        case "bluray_image_size":
          return { min: 100, max: 1000, step: 50 };
        case "bluray_score":
          return { min: 0, max: 100, step: 0.1 };
        case "bluray_single_score":
          return { min: 0, max: 100, step: 0.1 };
        case "rehash_cooldown":
          return { min: 0, max: 300, step: 5 };
        case "screens_per_row":
          return { min: 1, max: 10, step: 1 };
        case "custom_layout":
          return { min: 1, max: 10, step: 1 };
        default:
          return { min: 0, max: 100, step: 1 };
      }
    };

    const limits = getFieldLimits(item.key);

    return (
      <div
        className={
          fullWidth
            ? "space-y-2"
            : "grid grid-cols-1 items-start gap-3 px-4 py-3 md:grid-cols-12"
        }
      >
        <div
          className={
            hideLabel ? "sr-only" : fullWidth ? "" : "col-span-1 md:col-span-4"
          }
        >
          <div className="flex items-center gap-2">
            <div className={labelClass}>{displayLabel}</div>
            {helpText && (
              <Tooltip content={helpText}>
                <InfoIcon
                  className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
                />
              </Tooltip>
            )}
          </div>
        </div>
        <div className={fullWidth ? "" : "col-span-1 md:col-span-7"}>
          <NumberInput
            id={fieldId}
            inputLabel={displayLabel}
            value={numericValue}
            onChange={(newValue) => {
              setNumericValue(newValue);
              onValueChange(path, String(newValue), {
                originalValue,
                isSensitive: false,
                isRedacted: false,
                readOnly: false,
              });
            }}
            min={limits.min}
            max={limits.max}
            step={limits.step}
            rejectOutOfRange={limits.rejectOutOfRange}
            isDarkMode={isDarkMode}
          />
        </div>
        {!fullWidth && <div className="col-span-1 text-right"></div>}
      </div>
    );
  }

  if (item.key === "default_torrent_client") {
    const originalValue =
      item.value === null || item.value === undefined ? "" : String(item.value);
    const currentClient = String(selectedValue || "");
    const currentClientKey = currentClient.toLowerCase();
    const configuredClients = Array.from(
      new Map(
        (torrentClients || [])
          .filter(Boolean)
          .map((client) => [String(client).toLowerCase(), String(client)]),
      ).values(),
    ).sort((left, right) => left.localeCompare(right));
    const configuredCurrentClient = configuredClients.find(
      (client) => client.toLowerCase() === currentClientKey,
    );
    const clientOptions = [
      {
        value: "",
        label:
          configuredClients.length > 0
            ? "Select a configured client..."
            : "No configured clients available",
      },
      ...(currentClient
        ? [
            {
              value: currentClient,
              label:
                configuredCurrentClient || `${currentClient} (Not configured)`,
            },
          ]
        : []),
      ...configuredClients
        .filter((client) => client.toLowerCase() !== currentClientKey)
        .map((client) => ({ value: client, label: client })),
    ];

    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label htmlFor={fieldId} className={labelClass}>
            {displayLabel}
          </label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`h-4 w-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <SelectDropdown
          id={fieldId}
          value={selectedValue}
          onChange={(newValue) => {
            setSelectedValue(newValue);
            onValueChange(path, newValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          options={clientOptions}
          isDarkMode={isDarkMode}
        />
      </div>
    );
  }

  if (item.key === "tracker_description_mode") {
    const originalValue =
      item.value === null || item.value === undefined ? "" : String(item.value);
    const modeOptions = TRACKER_DESCRIPTION_MODE_OPTIONS.map((option) => ({
      ...option,
    }));
    if (
      selectedValue &&
      !modeOptions.some((option) => option.value === selectedValue)
    ) {
      modeOptions.splice(1, 0, {
        value: selectedValue,
        label: `${selectedValue} (Unsupported)`,
      });
    }

    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label htmlFor={fieldId} className={labelClass}>
            {displayLabel}
          </label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`h-4 w-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <SelectDropdown
          id={fieldId}
          value={selectedValue}
          onChange={(newValue) => {
            setSelectedValue(newValue);
            onValueChange(path, newValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          options={modeOptions}
          isDarkMode={isDarkMode}
        />
      </div>
    );
  }

  if (item.key === "upload_order") {
    const originalValue =
      item.value === null || item.value === undefined ? "" : String(item.value);
    const uploadOrderOptions = [
      {
        value: "concurrent",
        label: "Concurrent — Upload to Usenet and torrent trackers together",
      },
      {
        value: "usenet",
        label: "Usenet first — Finish Usenet before torrent trackers",
      },
      {
        value: "tracker",
        label: "Torrent trackers first — Finish trackers before Usenet",
      },
    ];
    if (
      selectedValue &&
      !uploadOrderOptions.some((option) => option.value === selectedValue)
    ) {
      uploadOrderOptions.unshift({
        value: selectedValue,
        label: `${selectedValue} (Unsupported)`,
      });
    }

    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label htmlFor={fieldId} className={labelClass}>
            {displayLabel}
          </label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`h-4 w-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <SelectDropdown
          id={fieldId}
          value={selectedValue}
          onChange={(newValue) => {
            setSelectedValue(newValue);
            onValueChange(path, newValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          options={uploadOrderOptions}
          isDarkMode={isDarkMode}
        />
      </div>
    );
  }

  if (isContentLayoutField(item.key, pathParts)) {
    const contentLayoutOptions = [
      { value: "Original", label: "Original" },
      { value: "Subfolder", label: "Create Subfolder" },
      { value: "NoSubfolder", label: "Don't Create Subfolder" },
    ];
    if (
      !contentLayoutOptions.some((option) => option.value === selectedValue)
    ) {
      contentLayoutOptions.unshift({
        value: selectedValue,
        label: `${selectedValue || "Empty"} (Unsupported)`,
      });
    }

    const originalValue =
      item.value === null || item.value === undefined ? "" : String(item.value);

    return (
      <div className="space-y-2">
        <label htmlFor={fieldId} className={labelClass}>
          {displayLabel}
        </label>
        <SelectDropdown
          id={fieldId}
          value={selectedValue}
          onChange={(newValue) => {
            setSelectedValue(newValue);
            onValueChange(path, newValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          options={contentLayoutOptions}
          isDarkMode={isDarkMode}
        />
      </div>
    );
  }

  if (isMatchExistingContentField(item.key, pathParts)) {
    const matchExistingContentOptions = [
      { value: "", label: "Off (Use Path Mapping)" },
      { value: "prefer", label: "Prefer Existing Copy" },
      { value: "require", label: "Require Existing Copy" },
    ];
    // Mirror the runtime parser: case and spacing are ignored, True means "prefer" and False is off.
    const loweredExistingContentValue = selectedValue.trim().toLowerCase();
    const normalizedExistingContentValue =
      loweredExistingContentValue === "true"
        ? "prefer"
        : loweredExistingContentValue === "false"
          ? ""
          : loweredExistingContentValue;
    const existingContentValue = matchExistingContentOptions.some(
      (option) => option.value === normalizedExistingContentValue,
    )
      ? normalizedExistingContentValue
      : selectedValue;
    if (
      !matchExistingContentOptions.some(
        (option) => option.value === existingContentValue,
      )
    ) {
      matchExistingContentOptions.unshift({
        value: existingContentValue,
        label: `${existingContentValue} (Unsupported)`,
      });
    }

    const originalValue =
      item.value === null || item.value === undefined ? "" : String(item.value);

    return (
      <div className="space-y-2">
        <label htmlFor={fieldId} className={labelClass}>
          {displayLabel}
        </label>
        <SelectDropdown
          id={fieldId}
          value={existingContentValue}
          onChange={(newValue) => {
            setSelectedValue(newValue);
            onValueChange(path, newValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          options={matchExistingContentOptions}
          isDarkMode={isDarkMode}
        />
      </div>
    );
  }

  if (isLinkingField(item.key, pathParts)) {
    const linkingOptions = [
      { value: "", label: "None (Original Path)" },
      { value: "symlink", label: "Symbolic Link" },
      { value: "hardlink", label: "Hard Link" },
    ];

    const originalValue = String(item.value || "");

    return (
      <div
        className={
          fullWidth
            ? "space-y-2"
            : "grid grid-cols-1 items-start gap-3 px-4 py-3 md:grid-cols-12"
        }
      >
        <div
          className={
            hideLabel ? "sr-only" : fullWidth ? "" : "col-span-1 md:col-span-4"
          }
        >
          <div className="flex items-center gap-2">
            <div className={labelClass}>{displayLabel}</div>
            {helpText && (
              <Tooltip content={helpText}>
                <InfoIcon
                  className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
                />
              </Tooltip>
            )}
          </div>
        </div>
        <div className={fullWidth ? "" : "col-span-1 md:col-span-7"}>
          <SelectDropdown
            value={selectedValue}
            onChange={(newValue) => {
              setSelectedValue(newValue);
              onValueChange(path, newValue, {
                originalValue,
                isSensitive: false,
                isRedacted: false,
                readOnly: false,
              });
            }}
            options={linkingOptions}
            isDarkMode={isDarkMode}
          />
        </div>
        {!fullWidth && <div className="col-span-1 text-right"></div>}
      </div>
    );
  }

  if (item.key === "default_trackers") {
    const availableTrackers = getAvailableTrackers(item);

    return (
      <div className="col-span-full px-4 py-3">
        <div className="flex items-center gap-2 mb-2">
          <div className={labelClass}>{displayLabel}</div>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <div
          className={`rounded-lg border p-3 ${isDarkMode ? "border-gray-700 bg-gray-900/30" : "border-gray-200 bg-gray-50"}`}
        >
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-2">
            {availableTrackers.map((tracker) => (
              <label
                key={tracker}
                className={`flex items-center gap-2 text-xs ${isDarkMode ? "text-gray-200" : "text-gray-700"}`}
              >
                <input
                  type="checkbox"
                  checked={selected.has(tracker.toUpperCase())}
                  onChange={(e) => toggleTracker(tracker, e.target.checked)}
                  className="ua-theme-checkbox h-4 w-4"
                />
                <span>{getTrackerDisplayName(tracker)}</span>
              </label>
            ))}
          </div>
        </div>
      </div>
    );
  }

  if (item.key && item.key.startsWith("img_host_")) {
    const options = getImageHostOptions(item, allImageHosts);
    const [value, setValue] = useState(
      item.value === null || item.value === undefined
        ? ""
        : String(item.value).trim().toLowerCase(),
    );

    useEffect(() => {
      setValue(
        item.value === null || item.value === undefined
          ? ""
          : String(item.value).trim().toLowerCase(),
      );
    }, [item.value]);

    const originalValue =
      item.value === null || item.value === undefined
        ? ""
        : String(item.value).trim().toLowerCase();

    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label htmlFor={fieldId} className={labelClass}>
            {displayLabel}
          </label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <select
          id={fieldId}
          value={value}
          onChange={(e) => {
            const nextValue = e.target.value;
            setValue(nextValue);
            onValueChange(path, nextValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          className={inputClass}
        >
          <option value=""></option>
          {options.map((host) => (
            <option
              key={host}
              value={host}
              disabled={host !== value && usedImageHosts?.has(host)}
            >
              {IMAGE_HOST_LABELS[host] || host}
              {host !== value && usedImageHosts?.has(host)
                ? " — already selected"
                : ""}
            </option>
          ))}
        </select>
      </div>
    );
  }

  if (
    item.key === "injecting_client_list" ||
    item.key === "searching_client_list"
  ) {
    const normalizeClients = (value) => {
      if (Array.isArray(value)) {
        return value
          .filter((client) => client && typeof client === "string")
          .map((client) => client.trim());
      }
      if (typeof value === "string" && value.trim()) {
        try {
          const parsed = JSON.parse(value);
          if (Array.isArray(parsed)) {
            return parsed
              .filter((client) => client && typeof client === "string")
              .map((client) => client.trim());
          }
        } catch (e) {
          // If not valid JSON, treat as comma-separated string
          return value
            .split(",")
            .map((client) => client.trim())
            .filter((client) => client);
        }
      }
      return [];
    };

    const [selected, setSelected] = useState(() =>
      normalizeClients(item.value),
    );
    const [isOpen, setIsOpen] = useState(false);
    const [menuPosition, setMenuPosition] = useState(null);
    const dropdownRef = useRef(null);
    const triggerRef = useRef(null);
    const menuRef = useRef(null);
    const dropdownId = `${fieldId}--options`;

    useEffect(() => {
      setSelected(normalizeClients(item.value));
    }, [item.value]);

    // The menu is portaled with fixed positioning so section/accordion
    // containers with overflow-hidden cannot clip it.
    React.useLayoutEffect(() => {
      if (!isOpen) {
        setMenuPosition(null);
        return undefined;
      }
      const positionMenu = () => {
        if (!triggerRef.current) return;
        const bounds = triggerRef.current.getBoundingClientRect();
        const viewportHeight = document.documentElement.clientHeight;
        const spaceBelow = viewportHeight - bounds.bottom - 8;
        const spaceAbove = bounds.top - 8;
        const above = spaceBelow < Math.min(240, spaceAbove);
        setMenuPosition({
          left: bounds.left,
          width: bounds.width,
          maxHeight: Math.min(
            240,
            Math.max(0, above ? spaceAbove : spaceBelow),
          ),
          ...(above
            ? { bottom: viewportHeight - bounds.top + 4 }
            : { top: bounds.bottom + 4 }),
        });
      };
      positionMenu();
      window.addEventListener("resize", positionMenu);
      document.addEventListener("scroll", positionMenu, true);
      return () => {
        window.removeEventListener("resize", positionMenu);
        document.removeEventListener("scroll", positionMenu, true);
      };
    }, [isOpen, selected.length]);

    useEffect(() => {
      const handleClickOutside = (event) => {
        if (
          dropdownRef.current &&
          !dropdownRef.current.contains(event.target) &&
          !(menuRef.current && menuRef.current.contains(event.target))
        ) {
          setIsOpen(false);
        }
      };

      document.addEventListener("mousedown", handleClickOutside);
      return () =>
        document.removeEventListener("mousedown", handleClickOutside);
    }, []);

    const originalValue = normalizeClients(item.value);

    const toggleClient = (client) => {
      const newSelected = selected.includes(client)
        ? selected.filter((c) => c !== client)
        : [...selected, client];
      setSelected(newSelected);
      onValueChange(path, newSelected, {
        originalValue,
        isSensitive: false,
        isRedacted: false,
        readOnly: false,
      });
    };

    const removeClient = (clientToRemove, e) => {
      e.stopPropagation();
      const newSelected = selected.filter((c) => c !== clientToRemove);
      setSelected(newSelected);
      onValueChange(path, newSelected, {
        originalValue,
        isSensitive: false,
        isRedacted: false,
        readOnly: false,
      });
    };

    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label className={labelClass}>{displayLabel}</label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <div className={`relative ${isOpen ? "z-30" : ""}`} ref={dropdownRef}>
          <div
            ref={triggerRef}
            role="combobox"
            tabIndex={0}
            aria-controls={dropdownId}
            aria-expanded={isOpen}
            aria-haspopup="listbox"
            aria-label={displayLabel}
            className="ua-config-multiselect flex min-h-10 w-full cursor-pointer items-center justify-between gap-3 rounded-lg border px-3 py-2 text-sm"
            onClick={() => setIsOpen(!isOpen)}
            onKeyDown={(event) => {
              if (event.target !== event.currentTarget) return;
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                setIsOpen((open) => !open);
              } else if (event.key === "Escape") {
                setIsOpen(false);
              }
            }}
          >
            <div className="flex min-w-0 flex-1 flex-wrap gap-1">
              {selected.length === 0 ? (
                <span className="ua-config-service-description">
                  Select clients…
                </span>
              ) : (
                selected.map((client) => (
                  <span
                    key={client}
                    className="ua-config-list-tag inline-flex max-w-full items-center gap-1 rounded-md border px-2 py-1 text-xs font-semibold"
                  >
                    <span className="truncate">{client}</span>
                    <button
                      type="button"
                      aria-label={`Remove ${client} from ${displayLabel}`}
                      onClick={(e) => removeClient(client, e)}
                      className="ua-config-list-tag-remove inline-flex h-4 w-4 shrink-0 items-center justify-center rounded"
                    >
                      <LucideIcon name="x" className="h-3 w-3" />
                    </button>
                  </span>
                ))
              )}
            </div>
            <LucideIcon
              name="chevron-down"
              className={`ua-config-accordion-chevron h-4 w-4 shrink-0 transition-transform ${isOpen ? "rotate-180" : "rotate-0"}`}
            />
          </div>
          {isOpen &&
            menuPosition &&
            ReactDOM.createPortal(
              <div
                ref={menuRef}
                id={dropdownId}
                role="listbox"
                aria-multiselectable="true"
                style={menuPosition}
                className="ua-config-multiselect-menu fixed z-50 overflow-auto rounded-lg border shadow-lg"
              >
                {torrentClients.length === 0 ? (
                  <div className="ua-config-service-description px-3 py-2 text-sm">
                    No torrent clients configured
                  </div>
                ) : (
                  torrentClients.map((client) => (
                    <div
                      key={client}
                      role="option"
                      aria-selected={selected.includes(client)}
                      data-selected={
                        selected.includes(client) ? "true" : "false"
                      }
                      className="ua-config-multiselect-option cursor-pointer px-3 py-2"
                    >
                      <label className="flex w-full cursor-pointer items-center gap-2 text-sm">
                        <input
                          type="checkbox"
                          checked={selected.includes(client)}
                          onChange={() => toggleClient(client)}
                          className="ua-theme-checkbox h-4 w-4"
                        />
                        {client}
                      </label>
                    </div>
                  ))
                )}
              </div>,
              triggerRef.current?.closest(".ua-config-page") || document.body,
            )}
        </div>
      </div>
    );
  }

  // Special-case: render a dropdown for tonemapping algorithm selection
  if (item.key === "algorithm") {
    const algoOptions = [
      { value: "", label: "" },
      {
        value: "none",
        label:
          "none — Do not apply any tone map, only desaturate overbright pixels.",
      },
      {
        value: "clip",
        label:
          "clip — Hard-clip out-of-range values; accurate in-range colors.",
      },
      {
        value: "linear",
        label:
          "linear — Stretch reference gamut to a linear multiple of the display.",
      },
      {
        value: "gamma",
        label: "gamma — Fit a logarithmic transfer between the tone curves.",
      },
      {
        value: "reinhard",
        label:
          "reinhard — Preserve brightness with a simple curve; may flatten details.",
      },
      {
        value: "hable",
        label: "hable — Preserve dark/bright details better than reinhard.",
      },
      {
        value: "mobius",
        label:
          "mobius — Smoothly map out-of-range values while retaining colors.",
      },
    ];

    const originalValue =
      item.value === null || item.value === undefined ? "" : String(item.value);

    return (
      <div className="space-y-2">
        <div className="flex items-center gap-2">
          <label className={labelClass}>{displayLabel}</label>
          {helpText && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        <SelectDropdown
          value={selectedValue}
          onChange={(newValue) => {
            setSelectedValue(newValue);
            onValueChange(path, newValue, {
              originalValue,
              isSensitive: false,
              isRedacted: false,
              readOnly: false,
            });
          }}
          options={algoOptions}
          isDarkMode={isDarkMode}
        />
      </div>
    );
  }

  const rawValue =
    item.value === null || item.value === undefined
      ? ""
      : typeof item.value === "string"
        ? item.value
        : JSON.stringify(item.value);
  const sensitive = isSensitiveKeyForPath(item.key, pathParts);
  const readOnly = isReadOnlyKeyForPath(item.key, pathParts);
  const credentialHelp =
    pathParts[0] === "DEFAULT" ? INLINE_FIELD_HELP[item.key] : null;
  const canBrowseTorrentFolder =
    pathParts.includes("TORRENT_CLIENTS") &&
    ["torrent_storage_dir", "watch_folder"].includes(item.key) &&
    Boolean(onBrowseFolder);
  const originalValue =
    sensitive && String(rawValue).trim() !== "" ? "<REDACTED>" : rawValue;

  const [textValue, setTextValue] = useState(
    sensitive && String(rawValue).trim() !== "" ? "<REDACTED>" : rawValue,
  );
  const [redacted, setRedacted] = useState(
    sensitive && String(rawValue).trim() !== "",
  );
  const redactedFocusWasEdited = useRef(false);

  useEffect(() => {
    const nextRaw =
      item.value === null || item.value === undefined
        ? ""
        : typeof item.value === "string"
          ? item.value
          : JSON.stringify(item.value);
    const isRedacted = sensitive && String(nextRaw).trim() !== "";
    setTextValue(isRedacted ? "<REDACTED>" : nextRaw);
    setRedacted(isRedacted);
    redactedFocusWasEdited.current = false;
  }, [item.value, sensitive]);

  const onFocus = () => {
    if (redacted) {
      redactedFocusWasEdited.current = false;
      setTextValue("");
      setRedacted(false);
    }
  };

  const onBlur = () => {
    if (
      sensitive &&
      originalValue === "<REDACTED>" &&
      !redactedFocusWasEdited.current &&
      textValue === ""
    ) {
      setTextValue("<REDACTED>");
      setRedacted(true);
    }
  };

  return (
    <div className="space-y-2">
      <div
        className={
          hideLabel
            ? "sr-only"
            : "flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1"
        }
      >
        <div className="flex items-center gap-2">
          <label htmlFor={fieldId} className={labelClass}>
            {displayLabel}
          </label>
          {credentialHelp?.required && (
            <span className="ua-config-required-badge border font-semibold">
              Required
            </span>
          )}
          {helpText && !credentialHelp && (
            <Tooltip content={helpText}>
              <InfoIcon
                className={`w-4 h-4 ${isDarkMode ? "text-gray-400 hover:text-gray-300" : "text-gray-500 hover:text-gray-600"}`}
              />
            </Tooltip>
          )}
        </div>
        {labelStatus}
      </div>
      <div
        className={
          inputAction
            ? "ua-config-api-key-controls"
            : "flex flex-col gap-2 sm:flex-row"
        }
      >
        <input
          id={fieldId}
          type="text"
          value={textValue}
          onChange={(e) => {
            const nextValue = e.target.value;
            redactedFocusWasEdited.current = true;
            setTextValue(nextValue);
            setRedacted(false);
            onValueChange(path, nextValue, {
              originalValue,
              isSensitive: sensitive,
              isRedacted: false,
              readOnly,
            });
          }}
          onFocus={onFocus}
          onBlur={onBlur}
          disabled={readOnly}
          className={`${inputClass}${readOnly ? " opacity-70 cursor-not-allowed" : ""}`}
        />
        {inputAction}
        {canBrowseTorrentFolder && (
          <button
            type="button"
            className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-sm font-semibold"
            onClick={async () => {
              const selectedPath = await onBrowseFolder(displayLabel);
              if (!selectedPath) return;
              setTextValue(selectedPath);
              setRedacted(false);
              onValueChange(path, selectedPath, {
                originalValue,
                isSensitive: false,
                isRedacted: false,
                readOnly,
              });
            }}
          >
            Browse
          </button>
        )}
      </div>
      {credentialHelp && (
        <p className="ua-config-service-description text-xs leading-relaxed">
          {credentialHelp.description}
          {credentialHelp.href && credentialHelp.linkLabel && (
            <React.Fragment>
              {" "}
              <a
                href={credentialHelp.href}
                target="_blank"
                rel="noreferrer"
                className={`ua-config-service-action items-center gap-1 font-semibold hover:underline ${credentialHelp.linkOnNewLine ? "mt-0.5 flex" : "inline-flex"}`}
              >
                {credentialHelp.linkLabel}
                <LucideIcon name="external-link" className="h-3 w-3" />
              </a>
            </React.Fragment>
          )}
        </p>
      )}
      {externalToolStatus && <ExternalToolStatus status={externalToolStatus} />}
    </div>
  );
}

function MetadataCacheServices({
  item,
  pathParts,
  depth,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  expandedGroups,
  toggleGroup,
  torrentClients,
  onValueChange,
}) {
  const groupKey = [...pathParts, item.key].join("/");
  const isOpen = expandedGroups.has(groupKey);
  const services = item.children || [];
  const serviceByKey = new Map(
    services.map((service) => [String(service.key).toLowerCase(), service]),
  );
  const groupedServiceKeys = new Set(
    METADATA_CACHE_SERVICE_GROUPS.flatMap((group) => group.services),
  );
  const serviceGroups = METADATA_CACHE_SERVICE_GROUPS.map((group) => ({
    label: group.label,
    services: group.services
      .map((serviceKey) => serviceByKey.get(serviceKey))
      .filter(Boolean),
  })).filter((group) => group.services.length > 0);
  const otherServices = services.filter(
    (service) => !groupedServiceKeys.has(String(service.key).toLowerCase()),
  );
  if (otherServices.length > 0) {
    serviceGroups.push({ label: "Other", services: otherServices });
  }
  const helpText = (item.help || []).join(" ");

  return (
    <section
      data-config-path={groupKey}
      className="ua-config-accordion overflow-hidden rounded-xl border"
      data-open={isOpen ? "true" : "false"}
    >
      <button
        type="button"
        onClick={() => toggleGroup(groupKey)}
        className="ua-config-accordion-trigger flex w-full items-center justify-between gap-4 px-4 py-3 text-left"
        aria-expanded={isOpen}
      >
        <span className="min-w-0">
          <span className="block text-sm font-semibold">
            Service Cache Overrides
          </span>
          {helpText && (
            <span className="ua-config-service-description mt-1 block text-xs font-normal">
              {helpText}
            </span>
          )}
        </span>
        <span className="flex shrink-0 items-center gap-3">
          <span className="ua-config-service-action hidden text-xs font-medium sm:inline">
            {isOpen ? "Hide services" : `Show ${services.length} services`}
          </span>
          <span
            className="ua-config-accordion-chevron transition-transform"
            style={{
              transform: isOpen ? "rotate(90deg)" : "rotate(0deg)",
            }}
            aria-hidden="true"
          >
            <LucideIcon name="chevron-right" className="h-[18px] w-[18px]" />
          </span>
        </span>
      </button>

      {isOpen && (
        <div className="ua-config-accordion-panel border-t">
          {serviceGroups.map((serviceGroup) => (
            <section key={serviceGroup.label}>
              <h3 className="ua-config-service-group-title border-b px-4 py-3 text-xs font-semibold uppercase tracking-wider">
                {serviceGroup.label}
              </h3>
              <div>
                {serviceGroup.services.map((service) => {
                  const serviceKey = String(service.key).toLowerCase();
                  const serviceHelp = (service.help || []).join(" ");
                  return (
                    <div
                      key={service.key}
                      className="ua-config-service-row px-4 py-4"
                    >
                      <div className="min-w-0">
                        <h4 className="text-sm font-semibold">
                          {METADATA_CACHE_SERVICE_LABELS[serviceKey] ||
                            formatDisplayLabel(service.key)}
                        </h4>
                        {serviceHelp && (
                          <p className="ua-config-service-description mt-1 text-xs leading-relaxed">
                            {serviceHelp}
                          </p>
                        )}
                      </div>
                      {(service.children || []).map((field) => (
                        <ConfigLeaf
                          key={`${groupKey}/${service.key}/${field.key}`}
                          item={field}
                          pathParts={[...pathParts, item.key, service.key]}
                          depth={depth + 2}
                          isDarkMode={isDarkMode}
                          fullWidth={true}
                          allImageHosts={allImageHosts}
                          usedImageHosts={usedImageHosts}
                          torrentClients={torrentClients}
                          onValueChange={onValueChange}
                        />
                      ))}
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </section>
  );
}

/** Keep disabled override drafts across settings pages until the editing session is reset. */
const OverrideDraftContext = React.createContext(null);
const TrackerDefaultValuesContext = React.createContext({});
/** The setting being opened from the search, so collapsed blocks can expand. */
const ConfigSearchTargetContext = React.createContext(null);

/** Read stored or staged overrides without substituting example groups. */
const parseReleaseGroupOverrides = (value) => {
  try {
    const groups =
      typeof value === "string" ? JSON.parse(value) : (value ?? {});
    return groups &&
      typeof groups === "object" &&
      !Array.isArray(groups) &&
      Object.values(groups).every(
        (fields) =>
          fields && typeof fields === "object" && !Array.isArray(fields),
      )
      ? groups
      : null;
  } catch {
    return null;
  }
};

/** Compare mappings consistently when edits restore the original configuration. */
const serializeReleaseGroupOverrides = (groups) =>
  JSON.stringify(
    Object.fromEntries(
      Object.keys(groups)
        .sort()
        .map((name) => [
          name,
          Object.fromEntries(
            Object.keys(groups[name])
              .sort()
              .map((key) => [key, groups[name][key]]),
          ),
        ]),
    ),
  );

function ReleaseGroupOverrides({
  item,
  pathParts,
  pendingValue,
  trackerItems,
  pendingChanges,
  onValueChange,
}) {
  const draftCache = React.useContext(OverrideDraftContext);
  const defaults = React.useContext(TrackerDefaultValuesContext);
  const [isOpen, setIsOpen] = useState(false);
  const [openNames, setOpenNames] = useState(new Set());
  const [newName, setNewName] = useState("");
  const [renameTarget, setRenameTarget] = useState(null);
  const [renameName, setRenameName] = useState("");
  const [error, setError] = useState("");
  const originalGroups = parseReleaseGroupOverrides(item.value);
  const groups = parseReleaseGroupOverrides(pendingValue ?? item.value);
  const fields = item.override_fields || [];
  const path = [...pathParts, item.key];
  const pathKey = path.join("/");
  const searchTarget = React.useContext(ConfigSearchTargetContext);
  useEffect(() => {
    if (searchTarget?.paths[0] === pathKey) setIsOpen(true);
  }, [searchTarget, pathKey]);
  const fieldPrefix = path.join("--");
  const groupNames = Object.keys(groups || {});
  const globalGroups = parseReleaseGroupOverrides(defaults.tag_overrides);
  const inheritedField = (name, key) =>
    window.UAReleaseGroupInheritance.resolve({
      name,
      key,
      pathParts,
      defaults,
      globalGroups,
      trackerItems,
      pendingChanges,
    });

  const setFieldEnabled = (name, key, enabled) => {
    const nextValues = { ...groups[name] };
    if (enabled) {
      const value =
        draftCache.current.get(pathKey)?.get(name)?.get(key) ??
        inheritedField(name, key).value;
      const field = fields.find((field) => field.key === key);
      const fieldType = field?.field_type;
      nextValues[key] =
        fieldType === "boolean"
          ? ["true", "1", "yes", "on"].includes(
              String(value).trim().toLowerCase(),
            )
          : fieldType === "number" && value === ""
            ? field.field_min
            : value;
    } else {
      // Remember disabled values only for this editing session, outside the saved map.
      const scopeDrafts = draftCache.current.get(pathKey) || new Map();
      const groupDrafts = scopeDrafts.get(name) || new Map();
      groupDrafts.set(key, nextValues[key]);
      scopeDrafts.set(name, groupDrafts);
      draftCache.current.set(pathKey, scopeDrafts);
      delete nextValues[key];
    }
    updateGroups({ ...groups, [name]: nextValues });
  };

  const updateGroups = (nextGroups) =>
    onValueChange(path, serializeReleaseGroupOverrides(nextGroups), {
      originalValue: serializeReleaseGroupOverrides(originalGroups),
      isSensitive: false,
      isRedacted: false,
      readOnly: false,
    });

  const validateName = (name, currentName = null) => {
    const normalize = window.UAReleaseGroupInheritance.normalizeName;
    if (!normalize(name) || [...name].some((char) => char.charCodeAt(0) < 32)) {
      return "Enter a release group name.";
    }
    if (
      groupNames.some(
        (existing) =>
          existing !== currentName && normalize(existing) === normalize(name),
      )
    ) {
      return "That release group already exists. Case and leading hyphens are ignored.";
    }
    return "";
  };

  const addGroup = () => {
    setRenameTarget(null);
    const name = newName.trim();
    const message = validateName(name);
    setError(message);
    if (message) return;
    updateGroups({ ...groups, [name]: {} });
    setOpenNames((current) => new Set([...current, name]));
    setNewName("");
  };

  const renameGroup = () => {
    const name = renameName.trim();
    const message = validateName(name, renameTarget);
    setError(message);
    if (message) return;
    const scopeDrafts = draftCache.current.get(pathKey);
    if (scopeDrafts?.has(renameTarget)) {
      const groupDrafts = scopeDrafts.get(renameTarget);
      scopeDrafts.delete(renameTarget);
      scopeDrafts.set(name, groupDrafts);
    }
    updateGroups(
      Object.fromEntries(
        Object.entries(groups).map(([key, values]) => [
          key === renameTarget ? name : key,
          values,
        ]),
      ),
    );
    setOpenNames(
      (current) =>
        new Set([...current].map((key) => (key === renameTarget ? name : key))),
    );
    setRenameTarget(null);
  };

  return (
    <section
      data-config-path={pathKey}
      className="ua-config-accordion overflow-hidden rounded-xl border"
      data-open={isOpen ? "true" : "false"}
    >
      <button
        type="button"
        onClick={() => setIsOpen((open) => !open)}
        className="ua-config-accordion-trigger flex w-full items-center justify-between gap-4 px-4 py-3 text-left"
        aria-expanded={isOpen}
      >
        <span className="min-w-0">
          <span className="block text-sm font-semibold">
            Release Group Overrides
          </span>
          <span className="ua-config-service-description mt-1 block text-xs font-normal">
            {pathParts[0] === "TRACKERS"
              ? "Override description presentation settings for release groups on this tracker."
              : "Override description presentation settings for specific release groups."}
          </span>
        </span>
        <span className="ua-config-service-action shrink-0 text-xs font-medium">
          {isOpen
            ? "Hide"
            : `Show ${groupNames.length} ${groupNames.length === 1 ? "group" : "groups"}`}
        </span>
      </button>
      {isOpen && (
        <div className="ua-config-accordion-panel space-y-4 border-t p-4">
          {!originalGroups || !groups ? (
            <p role="alert" className="text-sm text-red-500">
              The existing release group configuration is not a dictionary of
              groups. Correct it in config.py before editing here.
            </p>
          ) : (
            <>
              <p className="ua-config-service-description text-xs leading-relaxed">
                For matching release groups, these overrides take priority over
                ordinary tracker and global settings. Tracker-specific group
                overrides take priority over global group overrides.
              </p>
              <p className="ua-config-service-description text-xs leading-relaxed">
                Names are matched without case or leading hyphens. Tick a field
                to enable its override. Disabled fields inherit their usual
                values; an enabled text field left empty uses blank text.
              </p>
              {pathParts[0] !== "TRACKERS" && (
                <p className="ua-config-service-description text-xs leading-relaxed">
                  Inherited values vary by tracker. New overrides start with
                  DEFAULT values; tracker-specific release-group overrides still
                  take priority.
                </p>
              )}
              {groupNames.length === 0 && (
                <p className="ua-config-service-description text-sm">
                  No release group overrides configured.
                </p>
              )}
              {groupNames.map((name) => {
                const values = groups[name];
                const isGroupOpen = openNames.has(name);
                const activeCount = Object.values(values).filter(
                  (value) => value !== null,
                ).length;
                const additionalKeys = Object.keys(values).filter(
                  (key) => !fields.some((field) => field.key === key),
                );
                return (
                  <div
                    key={name}
                    className="ua-config-accordion overflow-hidden rounded-lg border"
                    data-open={isGroupOpen ? "true" : "false"}
                  >
                    <div className="ua-config-accordion-trigger flex flex-wrap items-center gap-2 px-3 py-2">
                      <button
                        type="button"
                        aria-expanded={isGroupOpen}
                        aria-label={`Edit overrides for ${name}`}
                        className="flex min-w-0 flex-1 items-center gap-2 py-1 text-left"
                        onClick={() =>
                          setOpenNames((current) => {
                            const next = new Set(current);
                            if (next.has(name)) next.delete(name);
                            else next.add(name);
                            return next;
                          })
                        }
                      >
                        <span
                          className="ua-config-accordion-chevron shrink-0 transition-transform"
                          style={{
                            transform: isGroupOpen
                              ? "rotate(90deg)"
                              : "rotate(0deg)",
                          }}
                        >
                          <LucideIcon
                            name="chevron-right"
                            className="h-[18px] w-[18px]"
                          />
                        </span>
                        <span className="min-w-0">
                          <span className="block break-words text-sm font-semibold">
                            {name}
                          </span>
                          <span className="ua-config-service-description block text-xs">
                            {activeCount}{" "}
                            {activeCount === 1 ? "override" : "overrides"}
                          </span>
                        </span>
                      </button>
                      <button
                        type="button"
                        aria-label={`Rename group ${name}`}
                        className="ua-config-service-action rounded-md border px-2.5 py-1.5 text-xs font-semibold"
                        onClick={() => {
                          setRenameTarget(name);
                          setRenameName(name);
                          setError("");
                        }}
                      >
                        Rename
                      </button>
                      <button
                        type="button"
                        aria-label={`Remove group ${name}`}
                        className="rounded-md border border-red-500/40 px-2.5 py-1.5 text-xs font-semibold text-red-500 hover:bg-red-500/10"
                        onClick={() => {
                          draftCache.current.get(pathKey)?.delete(name);
                          updateGroups(
                            Object.fromEntries(
                              Object.entries(groups).filter(
                                ([key]) => key !== name,
                              ),
                            ),
                          );
                          if (renameTarget === name) setRenameTarget(null);
                          setError("");
                        }}
                      >
                        Remove
                      </button>
                    </div>
                    {renameTarget === name && (
                      <form
                        className="flex flex-wrap items-end gap-2 border-t p-3"
                        onSubmit={(event) => {
                          event.preventDefault();
                          renameGroup();
                        }}
                      >
                        <label className="w-full text-xs font-medium sm:min-w-0 sm:flex-1">
                          New name for {name}
                          <input
                            value={renameName}
                            onChange={(event) =>
                              setRenameName(event.target.value)
                            }
                            className="ua-config-input mt-1 w-full rounded-md border px-3 py-2 text-sm"
                          />
                        </label>
                        <button
                          type="submit"
                          className="ua-config-service-action rounded-md border px-3 py-2 text-xs font-semibold"
                        >
                          Apply name
                        </button>
                        <button
                          type="button"
                          className="ua-config-service-action rounded-md border px-3 py-2 text-xs"
                          onClick={() => {
                            setRenameTarget(null);
                            setError("");
                          }}
                        >
                          Cancel
                        </button>
                        {error && (
                          <p
                            role="alert"
                            className="w-full text-sm text-red-500"
                          >
                            {error}
                          </p>
                        )}
                      </form>
                    )}
                    {isGroupOpen && (
                      <div className="ua-config-accordion-panel space-y-3 border-t p-4">
                        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
                          {fields.map((field) => {
                            const label = formatConfigFieldLabel(
                              field.key,
                              path,
                            );
                            const enabled =
                              Object.hasOwn(values, field.key) &&
                              values[field.key] !== null;
                            const textId = `${fieldPrefix}--${encodeURIComponent(name)}--${field.key}`;
                            const inherited = inheritedField(name, field.key);
                            return (
                              <div
                                key={field.key}
                                className="flex min-w-0 flex-col gap-2"
                              >
                                <div className="flex items-center gap-2">
                                  <label className="flex min-w-0 cursor-pointer items-center gap-2 text-sm font-medium">
                                    <input
                                      type="checkbox"
                                      checked={enabled}
                                      aria-label={`Override ${label} for ${name}`}
                                      className="ua-theme-checkbox h-4 w-4 shrink-0"
                                      onChange={(event) =>
                                        setFieldEnabled(
                                          name,
                                          field.key,
                                          event.target.checked,
                                        )
                                      }
                                    />
                                    <span>{label}</span>
                                  </label>
                                  {field.help?.length > 0 && (
                                    <Tooltip content={field.help.join("\n")}>
                                      <InfoIcon className="ua-config-service-description h-4 w-4 shrink-0" />
                                    </Tooltip>
                                  )}
                                </div>
                                {field.field_type === "boolean" ? (
                                  <select
                                    id={textId}
                                    aria-label={`${label} for ${name}`}
                                    aria-describedby={`${textId}--source`}
                                    disabled={!enabled}
                                    value={
                                      !enabled && inherited.preview === ""
                                        ? ""
                                        : ["true", "1", "yes", "on"].includes(
                                              String(
                                                enabled
                                                  ? values[field.key]
                                                  : inherited.value,
                                              )
                                                .trim()
                                                .toLowerCase(),
                                            )
                                          ? "true"
                                          : "false"
                                    }
                                    className="ua-config-input mt-auto w-full rounded-md border px-3 py-2 text-sm disabled:cursor-not-allowed disabled:opacity-50"
                                    onChange={(event) =>
                                      updateGroups({
                                        ...groups,
                                        [name]: {
                                          ...values,
                                          [field.key]:
                                            event.target.value === "true",
                                        },
                                      })
                                    }
                                  >
                                    {!enabled && inherited.preview === "" && (
                                      <option value="">
                                        {inherited.placeholder}
                                      </option>
                                    )}
                                    <option value="true">True</option>
                                    <option value="false">False</option>
                                  </select>
                                ) : (
                                  <input
                                    id={textId}
                                    type={
                                      field.field_type === "number"
                                        ? "number"
                                        : "text"
                                    }
                                    min={
                                      field.field_type === "number"
                                        ? field.field_min
                                        : undefined
                                    }
                                    step={
                                      field.field_type === "number"
                                        ? 1
                                        : undefined
                                    }
                                    aria-label={`${label} for ${name}`}
                                    aria-describedby={`${textId}--source`}
                                    disabled={!enabled}
                                    value={
                                      enabled
                                        ? values[field.key]
                                        : inherited.preview
                                    }
                                    placeholder={
                                      enabled ? "" : inherited.placeholder
                                    }
                                    className="ua-config-input mt-auto w-full rounded-md border px-3 py-2 text-sm disabled:cursor-not-allowed disabled:opacity-50"
                                    onChange={(event) =>
                                      updateGroups({
                                        ...groups,
                                        [name]: {
                                          ...values,
                                          [field.key]: event.target.value,
                                        },
                                      })
                                    }
                                    onBlur={(event) => {
                                      if (
                                        field.field_type === "number" &&
                                        event.target.value === ""
                                      ) {
                                        updateGroups({
                                          ...groups,
                                          [name]: {
                                            ...values,
                                            [field.key]:
                                              field.field_min > 0
                                                ? Math.max(
                                                    field.field_min,
                                                    Number(inherited.value) ||
                                                      field.field_min,
                                                  )
                                                : 0,
                                          },
                                        });
                                      }
                                    }}
                                  />
                                )}
                                <span
                                  id={`${textId}--source`}
                                  className="ua-config-service-description text-xs"
                                >
                                  {enabled
                                    ? inherited.overrideLabel
                                    : inherited.inheritedLabel}
                                </span>
                              </div>
                            );
                          })}
                        </div>
                        {additionalKeys.length > 0 && (
                          <p className="ua-config-service-description text-xs">
                            Additional existing fields are preserved:{" "}
                            {additionalKeys.join(", ")}.
                          </p>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
              <form
                className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-end"
                onSubmit={(event) => {
                  event.preventDefault();
                  addGroup();
                }}
              >
                <label className="min-w-0 flex-1 text-sm font-medium">
                  Release group name
                  <input
                    value={newName}
                    onChange={(event) => setNewName(event.target.value)}
                    placeholder="e.g. MyGroup"
                    className="ua-config-input mt-1 w-full rounded-md border px-3 py-2"
                  />
                </label>
                <button
                  type="submit"
                  className="ua-config-service-action rounded-md border px-3 py-2 text-sm font-semibold"
                >
                  Add group
                </button>
              </form>
              {error && renameTarget === null && (
                <p role="alert" className="text-sm text-red-500">
                  {error}
                </p>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}

function SettingsReauthModal({ totpRequired, onCancel, onConfirmed }) {
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const dialogRef = useModalFocus(onCancel);

  const submit = async (event) => {
    event.preventDefault();
    if (submitting || !password || (totpRequired && !totpCode.trim())) return;
    setSubmitting(true);
    setError("");
    try {
      const response = await apiFetch(`${API_BASE}/settings_reauth`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password, totp_code: totpCode.trim() }),
      });
      let data = {};
      try {
        data = await response.json();
      } catch (_error) {
        data = {};
      }
      if (response.ok && data.success) {
        onConfirmed();
        return;
      }
      setPassword("");
      setTotpCode("");
      setError(
        response.status === 429
          ? "Too many attempts. Try again later."
          : data.error || "Password or 2FA code did not match.",
      );
    } catch (_error) {
      setError("Unable to confirm the password. Try again.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[80] flex items-center justify-center bg-black/60 p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <form
        ref={dialogRef}
        className="ua-config-modal w-full max-w-md overflow-hidden rounded-xl border shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-reauth-title"
        tabIndex="-1"
        onSubmit={submit}
      >
        <div className="ua-config-section-heading border-b px-4 py-3">
          <h2 id="settings-reauth-title" className="text-base font-semibold">
            Confirm your password
          </h2>
          <p className="ua-config-service-description mt-1 text-xs">
            Settings can change which programs Upload Assistant runs, so changes
            need a recent password confirmation. You won&apos;t be asked again
            for 15 minutes.
          </p>
        </div>
        <div className="space-y-3 p-4">
          <div className="space-y-1">
            <label
              htmlFor="settings-reauth-password"
              className="text-sm font-semibold"
            >
              Password
            </label>
            <input
              id="settings-reauth-password"
              type="password"
              value={password}
              className="ua-config-input w-full rounded-lg border px-3 py-2"
              autoComplete="current-password"
              data-ua-modal-initial-focus
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>
          {totpRequired && (
            <div className="space-y-1">
              <label
                htmlFor="settings-reauth-totp"
                className="text-sm font-semibold"
              >
                2FA code
              </label>
              <input
                id="settings-reauth-totp"
                type="text"
                inputMode="numeric"
                value={totpCode}
                className="ua-config-input w-full rounded-lg border px-3 py-2"
                autoComplete="one-time-code"
                onChange={(event) => setTotpCode(event.target.value)}
              />
            </div>
          )}
          {error && (
            <p className="text-sm text-red-500" role="alert">
              {error}
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t px-4 py-3">
          <button
            type="button"
            className="ua-config-service-action rounded-lg border px-4 py-2 text-sm font-semibold"
            onClick={onCancel}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="ua-config-save-button rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
            disabled={
              submitting || !password || (totpRequired && !totpCode.trim())
            }
          >
            {submitting ? "Confirming…" : "Confirm"}
          </button>
        </div>
      </form>
    </div>
  );
}

function FolderPickerModal({ fieldLabel, onCancel, onSelect }) {
  const [pathHistory, setPathHistory] = useState([]);
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const currentPath = pathHistory[pathHistory.length - 1] || "";
  const dialogRef = useModalFocus(onCancel);

  useEffect(() => {
    let active = true;
    const loadFolders = async () => {
      setLoading(true);
      setError("");
      try {
        const endpoint = currentPath
          ? `${API_BASE}/browse?path=${encodeURIComponent(currentPath)}`
          : `${API_BASE}/browse_roots`;
        const response = await apiFetch(endpoint);
        const data = await response.json();
        if (!response.ok || !data.success) {
          throw new Error(data.error || "Unable to browse folders");
        }
        if (active) {
          setItems((data.items || []).filter((item) => item.type === "folder"));
        }
      } catch (loadError) {
        if (active) {
          setItems([]);
          setError(loadError.message || "Unable to browse folders");
        }
      } finally {
        if (active) setLoading(false);
      }
    };
    loadFolders();
    return () => {
      active = false;
    };
  }, [currentPath]);

  const openFolder = (path) => {
    setPathHistory((history) => [...history, path]);
  };

  const goBack = () => {
    setPathHistory((history) => history.slice(0, -1));
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <section
        ref={dialogRef}
        className="ua-config-modal flex max-h-[80vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl border shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="folder-picker-title"
        tabIndex="-1"
      >
        <div className="ua-config-section-heading border-b px-4 py-3">
          <h2 id="folder-picker-title" className="text-base font-semibold">
            Choose {fieldLabel || "Folder"}
          </h2>
          <p className="ua-config-service-description mt-1 text-xs">
            Folders visible to Upload Assistant are shown here.
          </p>
        </div>

        <div className="flex items-center gap-3 border-b px-4 py-3">
          <button
            type="button"
            className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
            disabled={pathHistory.length === 0}
            onClick={goBack}
          >
            Back
          </button>
          <span className="min-w-0 truncate text-sm" title={currentPath}>
            {currentPath || "Browse roots"}
          </span>
        </div>

        <div className="min-h-48 flex-1 overflow-y-auto p-3">
          {loading && (
            <div className="ua-config-service-description p-3 text-sm">
              Loading folders...
            </div>
          )}
          {!loading && error && (
            <div className="rounded-lg border border-red-500/40 p-3 text-sm text-red-500">
              {error}
            </div>
          )}
          {!loading && !error && items.length === 0 && (
            <div className="ua-config-service-description p-3 text-sm">
              No folders are available here.
            </div>
          )}
          {!loading && !error && items.length > 0 && (
            <div className="space-y-2">
              {items.map((item) => (
                <button
                  key={item.path}
                  type="button"
                  className="ua-config-folder-row flex w-full items-center gap-3 rounded-lg border px-3 py-2.5 text-left"
                  onClick={() => openFolder(item.path)}
                >
                  <LucideIcon name="folder" className="h-4 w-4" />
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-medium">
                      {item.name}
                    </span>
                    {item.subtitle && (
                      <span className="ua-config-service-description block truncate text-xs">
                        {item.subtitle}
                      </span>
                    )}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="flex flex-wrap justify-end gap-2 border-t px-4 py-3">
          <button
            type="button"
            className="ua-config-service-action rounded-lg border px-4 py-2 text-sm font-semibold"
            onClick={onCancel}
          >
            Cancel
          </button>
          <button
            type="button"
            className="ua-config-save-button rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
            disabled={!currentPath}
            onClick={() => onSelect(currentPath)}
          >
            Select This Folder
          </button>
        </div>
      </section>
    </div>
  );
}

function TorrentClientCreator({ templateItems, configuredNames, onAddClient }) {
  const templateChoices = Object.entries(TORRENT_CLIENT_TEMPLATE_LABELS)
    .filter(([templateName]) =>
      templateItems.some((item) => item.key === templateName),
    )
    .map(([templateName, label]) => ({ templateName, label }));
  const [isOpen, setIsOpen] = useState(false);
  const [templateName, setTemplateName] = useState(
    templateChoices[0]?.templateName || "",
  );
  const [clientName, setClientName] = useState("");
  const [message, setMessage] = useState("");
  const normalizedName = clientName.trim();
  const validName = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(normalizedName);
  const nameTaken = configuredNames.has(normalizedName.toLowerCase());

  const addClient = (event) => {
    event.preventDefault();
    if (!validName || nameTaken || !templateName) return;
    setMessage("");
    try {
      onAddClient(normalizedName, templateName);
      setClientName("");
      setIsOpen(false);
    } catch (error) {
      setMessage(error.message || "Failed to add torrent client");
    }
  };

  return (
    <section
      className="ua-config-accordion overflow-hidden rounded-xl border"
      data-open={isOpen ? "true" : "false"}
    >
      <button
        type="button"
        className="ua-config-accordion-trigger flex w-full items-center justify-between gap-4 px-4 py-3 text-left"
        onClick={() => setIsOpen((open) => !open)}
        aria-expanded={isOpen}
      >
        <span className="min-w-0">
          <span className="block text-sm font-semibold">
            Add Torrent Client
          </span>
          <span className="ua-config-service-description mt-1 block text-xs font-normal">
            Create a named client from one of the supported connection
            templates.
          </span>
        </span>
        <span
          className="ua-config-accordion-chevron shrink-0 transition-transform"
          style={{ transform: isOpen ? "rotate(90deg)" : "rotate(0deg)" }}
          aria-hidden="true"
        >
          <LucideIcon name="chevron-right" className="h-[18px] w-[18px]" />
        </span>
      </button>

      {isOpen && (
        <form
          className="ua-config-accordion-panel border-t p-4"
          onSubmit={addClient}
        >
          <div className="grid grid-cols-1 items-start gap-4 md:grid-cols-2">
            <div className="space-y-2">
              <label
                htmlFor="new-torrent-client-name"
                className="text-sm font-semibold"
              >
                Client Name
              </label>
              <input
                id="new-torrent-client-name"
                type="text"
                value={clientName}
                onChange={(event) => setClientName(event.target.value)}
                placeholder="seedbox_qbit"
                className="ua-config-input w-full rounded-lg border px-3 py-2"
                autoComplete="off"
              />
              <p className="ua-config-service-description text-xs">
                This name is used by Client Selection and may contain letters,
                numbers, hyphens and underscores.
              </p>
            </div>
            <div className="space-y-2">
              <label
                htmlFor="new-torrent-client-template"
                className="text-sm font-semibold"
              >
                Client Type
              </label>
              <div className="flex flex-col gap-3 md:flex-row md:items-center">
                <select
                  id="new-torrent-client-template"
                  value={templateName}
                  onChange={(event) => setTemplateName(event.target.value)}
                  className="ua-config-select min-w-0 flex-1 rounded-lg border px-3 py-2"
                >
                  {templateChoices.map((choice) => (
                    <option
                      key={choice.templateName}
                      value={choice.templateName}
                    >
                      {choice.label}
                    </option>
                  ))}
                </select>
                <button
                  type="submit"
                  className="ua-config-save-button w-full rounded-lg px-4 py-2 text-sm font-semibold md:w-auto"
                  disabled={!validName || nameTaken || !templateName}
                >
                  Add Client
                </button>
              </div>
            </div>
          </div>
          {normalizedName && !validName && (
            <p className="mt-3 text-sm text-red-500">
              Enter a valid client name using letters, numbers, hyphens or
              underscores.
            </p>
          )}
          {nameTaken && (
            <p className="mt-3 text-sm text-red-500">
              A client with that name already exists.
            </p>
          )}
          {message && <p className="mt-3 text-sm text-red-500">{message}</p>}
        </form>
      )}
    </section>
  );
}

function RenameTorrentClientModal({
  sourceName,
  existingNames,
  onCancel,
  onRename,
}) {
  const [clientName, setClientName] = useState(sourceName);
  const normalizedName = clientName.trim();
  const validName = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(normalizedName);
  const unchanged =
    normalizedName.toLowerCase() === String(sourceName).toLowerCase();
  const nameTaken = (existingNames || []).some(
    (name) =>
      String(name).toLowerCase() === normalizedName.toLowerCase() &&
      String(name).toLowerCase() !== String(sourceName).toLowerCase(),
  );
  const dialogRef = useModalFocus(onCancel);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onCancel();
      }}
    >
      <form
        ref={dialogRef}
        className="ua-config-modal w-full max-w-md overflow-hidden rounded-xl border shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="rename-client-title"
        tabIndex="-1"
        onSubmit={(event) => {
          event.preventDefault();
          if (validName && !unchanged && !nameTaken) onRename(normalizedName);
        }}
      >
        <div className="ua-config-section-heading border-b px-4 py-3">
          <h2 id="rename-client-title" className="text-base font-semibold">
            Rename {sourceName}
          </h2>
          <p className="ua-config-service-description mt-1 text-xs">
            Client Selection references will be updated automatically.
          </p>
        </div>
        <div className="space-y-2 p-4">
          <label htmlFor="rename-client-name" className="text-sm font-semibold">
            Client Name
          </label>
          <input
            id="rename-client-name"
            type="text"
            value={clientName}
            className="ua-config-input w-full rounded-lg border px-3 py-2"
            autoComplete="off"
            data-ua-modal-initial-focus
            onFocus={(event) => event.target.select()}
            onChange={(event) => setClientName(event.target.value)}
          />
          {normalizedName && !validName && (
            <p className="text-sm text-red-500">
              Use letters, numbers, hyphens or underscores, up to 64 characters.
            </p>
          )}
          {nameTaken && (
            <p className="text-sm text-red-500">
              A client with that name already exists.
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2 border-t px-4 py-3">
          <button
            type="button"
            className="ua-config-service-action rounded-lg border px-4 py-2 text-sm font-semibold"
            onClick={onCancel}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="ua-config-save-button rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
            disabled={!validName || unchanged || nameTaken}
          >
            Rename Client
          </button>
        </div>
      </form>
    </div>
  );
}

function HelpResourcesModal({
  updateStatus,
  isCheckingForUpdates,
  onCheckForUpdates,
  onOpenChangelog,
  onClose,
}) {
  const resourceGroups = window.UAHelpResourceGroups || [];
  const dialogRef = useModalFocus(onClose);
  const updateMessage = isCheckingForUpdates
    ? "Checking GitHub for the latest release… This can take up to 15 seconds."
    : !updateStatus
      ? "No update check has completed yet."
      : !updateStatus.success
        ? updateStatus.error || "Unable to check for updates."
        : updateStatus.enabled === false
          ? "Automatic update notifications are disabled. You can still check manually."
          : updateStatus.update_available
            ? `${updateStatus.latest_version} is available. You have ${updateStatus.current_version}.`
            : `You’re up to date (${updateStatus.current_version || window.UA_APP_VERSION}).`;

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/60 p-3 sm:p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={dialogRef}
        className="ua-config-modal ua-config-help-modal flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border shadow-2xl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="help-resources-title"
        tabIndex="-1"
      >
        <div className="ua-config-section-heading flex items-start justify-between gap-4 border-b px-4 py-3 sm:px-5 sm:py-4">
          <div>
            <h2 id="help-resources-title" className="text-lg font-semibold">
              Help &amp; Resources
            </h2>
            <p className="ua-config-service-description mt-1 text-sm">
              Official Upload Assistant documentation and setup guides.
            </p>
          </div>
          <button
            type="button"
            className="ua-config-icon-button shrink-0 p-0"
            aria-label="Close help and resources"
            data-ua-modal-initial-focus
            onClick={onClose}
          >
            <LucideIcon name="x" className="h-4 w-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto p-4 sm:p-5">
          <div className="ua-config-state-panel mb-4 rounded-lg border p-3 text-sm">
            These links open GitHub in a new tab, keeping guidance aligned with
            the upstream development documentation.
          </div>
          <section className="ua-config-state-panel mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3">
            <div className="min-w-0">
              <h3 className="text-sm font-semibold">Updates</h3>
              <p className="ua-config-service-description mt-1 text-xs">
                {updateMessage}
              </p>
            </div>
            <div className="flex shrink-0 flex-wrap gap-2">
              <button
                type="button"
                className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold"
                onClick={onOpenChangelog}
              >
                View changelog
              </button>
              <button
                type="button"
                className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold disabled:cursor-wait disabled:opacity-60"
                disabled={isCheckingForUpdates}
                onClick={onCheckForUpdates}
              >
                {isCheckingForUpdates ? "Checking…" : "Check now"}
              </button>
            </div>
          </section>
          <div className="grid gap-4 md:grid-cols-2">
            {resourceGroups.map((group) => (
              <section
                key={group.title}
                className="ua-config-state-panel rounded-xl border p-3 sm:p-4"
              >
                <h3 className="mb-3 text-sm font-semibold">{group.title}</h3>
                <div className="space-y-2">
                  {group.links.map((link) => (
                    <a
                      key={link.href}
                      href={link.href}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="ua-config-folder-row flex items-center justify-between gap-3 rounded-lg border px-3 py-2.5"
                    >
                      <span className="min-w-0">
                        <span className="block text-sm font-semibold">
                          {link.label}
                        </span>
                        <span className="ua-config-service-description mt-0.5 block text-xs">
                          {link.description}
                        </span>
                      </span>
                      <LucideIcon
                        name="external-link"
                        className="ua-config-service-action h-4 w-4 shrink-0"
                      />
                    </a>
                  ))}
                </div>
              </section>
            ))}
          </div>
        </div>

        <div className="flex justify-end border-t px-4 py-3 sm:px-5">
          <a
            href="https://github.com/wastaken7/Upload-Assistant/tree/development/docs"
            target="_blank"
            rel="noopener noreferrer"
            className="ua-config-service-action inline-flex items-center gap-2 rounded-lg border px-4 py-2 text-sm font-semibold"
          >
            Browse all documentation
            <LucideIcon name="external-link" className="h-4 w-4" />
          </a>
        </div>
      </section>
    </div>
  );
}

function TorrentClientSettings({
  items,
  pathParts,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  torrentClients,
  onBrowseFolder,
  onValueChange,
}) {
  const editableItems = (items || []).filter(
    (item) => item.key !== "torrent_client",
  );
  const itemByKey = new Map(editableItems.map((item) => [item.key, item]));
  const linkingItem = itemByKey.get("linking");
  const [linkingValue, setLinkingValue] = useState(
    String(linkingItem?.value || ""),
  );

  useEffect(() => {
    setLinkingValue(String(linkingItem?.value || ""));
  }, [linkingItem?.value]);

  const handleValueChange = (path, value, meta) => {
    if (path[path.length - 1] === "linking") {
      setLinkingValue(String(value || ""));
    }
    onValueChange(path, value, meta);
  };

  const groupDefinitions = [
    {
      id: "connection",
      title: "Connection & Authentication",
      keys: [
        "qui_proxy_url",
        "qbit_url",
        "qbit_port",
        "qbit_user",
        "qbit_pass",
        "qbit_api_key",
        "rtorrent_url",
        "deluge_url",
        "deluge_port",
        "deluge_user",
        "deluge_pass",
        "transmission_protocol",
        "transmission_host",
        "transmission_port",
        "transmission_path",
        "transmission_username",
        "transmission_password",
      ],
    },
    {
      id: "storage",
      title: itemByKey.has("enable_search") ? "Search & Storage" : "Storage",
      keys: ["enable_search", "torrent_storage_dir"],
    },
    {
      id: "organization",
      title: "Tags & Categories",
      keys: [
        "super_seed_trackers",
        "use_tracker_as_tag",
        "qbit_tag",
        "qbit_cat",
        "rtorrent_label",
        "transmission_label",
      ],
    },
    {
      id: "cross-seed",
      title: "Cross-Seed Settings",
      keys: ["qbit_cross_tag", "qbit_cross_cat", "content_layout"],
    },
    {
      id: "linking",
      title: "Linking",
      keys: linkingValue
        ? ["linking", "allow_fallback", "linked_folder"]
        : ["linking"],
    },
    {
      id: "existing-content",
      title: "Existing Content",
      keys: ["match_existing_content"],
    },
    {
      id: "watch",
      title: "Watch Folder",
      keys: ["watch_folder"],
    },
  ];

  const groupedKeys = new Set(groupDefinitions.flatMap((group) => group.keys));
  // Linking-only controls should remain hidden while no linking mode is selected,
  // rather than falling through into the generic Additional Settings group.
  groupedKeys.add("allow_fallback");
  groupedKeys.add("linked_folder");
  groupedKeys.add("local_path");
  groupedKeys.add("remote_path");
  const groups = groupDefinitions
    .map((group) => ({
      ...group,
      items: group.keys.map((key) => itemByKey.get(key)).filter(Boolean),
    }))
    .filter((group) => group.items.length > 0);
  const additionalItems = editableItems.filter(
    (item) => !groupedKeys.has(item.key),
  );
  if (additionalItems.length > 0) {
    groups.push({
      id: "additional",
      title: "Additional Settings",
      items: additionalItems,
    });
  }

  const localPathItem = itemByKey.get("local_path");
  const remotePathItem = itemByKey.get("remote_path");
  const torrentStorageItem = itemByKey.get("torrent_storage_dir");
  const hasQbitTorrentStorageWarning =
    Array.isArray(torrentStorageItem?.help) &&
    torrentStorageItem.help.some((line) => /SQLite Mode/i.test(String(line)));

  const renderField = (item) => {
    const isWideList = ["super_seed_trackers", "linked_folder"].includes(
      item.key,
    );
    return (
      <div
        key={item.key}
        className={isWideList ? "md:col-span-2 xl:col-span-3" : ""}
      >
        <ConfigLeaf
          item={item}
          pathParts={pathParts}
          isDarkMode={isDarkMode}
          fullWidth={true}
          allImageHosts={allImageHosts}
          usedImageHosts={usedImageHosts}
          torrentClients={torrentClients}
          onBrowseFolder={onBrowseFolder}
          onValueChange={handleValueChange}
        />
      </div>
    );
  };

  return (
    <div className="space-y-4">
      {groups.map((group) => (
        <section
          key={group.id}
          className="ua-config-client-settings-group overflow-hidden rounded-lg border"
        >
          <div className="ua-config-section-heading border-b px-4 py-2.5">
            <h3 className="text-sm font-semibold">{group.title}</h3>
          </div>
          <div className="p-4">
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {group.items.map(renderField)}
            </div>
            {group.id === "storage" && itemByKey.has("enable_search") && (
              <p className="ua-config-service-description mt-3 text-xs leading-relaxed">
                <span className="font-semibold">Enable Search:</span> Search
                this client for an existing torrent that matches your files so
                its hash can be reused, avoiding unnecessary rehashing.
              </p>
            )}
            {group.id === "storage" && hasQbitTorrentStorageWarning && (
              <p className="ua-config-service-description mt-3 text-xs leading-relaxed">
                <span className="font-semibold">
                  Torrent Storage Directory:
                </span>{" "}
                Optionally select qBittorrent&apos;s BT_backup directory to
                speed up existing-torrent validation with qui/API search. Do not
                configure this when qBittorrent is using SQLite mode.
              </p>
            )}
            {group.id === "organization" &&
              itemByKey.has("use_tracker_as_tag") && (
                <p className="ua-config-service-description mt-3 text-xs leading-relaxed">
                  <span className="font-semibold">Use Tracker as Tag:</span>{" "}
                  When enabled, UA uses the tracker acronym as the qBittorrent
                  tag unless an explicit upload tag or cross-seed tag takes
                  precedence.
                </p>
              )}
            {group.id === "cross-seed" && (
              <div className="ua-config-service-description mt-3 space-y-1 text-xs leading-relaxed">
                <p>
                  <span className="font-semibold">
                    Cross-Seed Tag and Category:
                  </span>{" "}
                  Applied when UA adds a torrent as a cross-seed. Leave them
                  blank to use the normal qBittorrent tag and category rules.
                </p>
                <p>
                  <span className="font-semibold">Content Layout:</span>{" "}
                  Controls qBittorrent&apos;s content layout for every torrent
                  added through this client, including regular uploads. Leave it
                  as Original unless your save-path structure requires a
                  different layout.
                </p>
              </div>
            )}
            {group.id === "existing-content" && (
              <p className="ua-config-service-description mt-3 text-xs leading-relaxed">
                <span className="font-semibold">Match Existing Content:</span>{" "}
                For a client that seeds its own copy of your files, such as a
                seedbox. Before adding, UA looks in this client for a complete
                torrent with the same files and seeds from its folder, without
                path mapping or linking. Prefer falls back to the path mapping
                when no copy is found; Require skips this client instead.
              </p>
            )}
            {group.id === "linking" && (
              <div className="ua-config-service-description mt-3 space-y-1 text-xs leading-relaxed">
                <p>
                  <span className="font-semibold">Linking:</span> Choose
                  Symbolic Link or Hard Link to create tracker-specific linked
                  content. Leave it disabled to use the original path.
                </p>
                {linkingValue ? (
                  <React.Fragment>
                    <p>
                      <span className="font-semibold">Allow Fallback:</span>{" "}
                      When enabled, UA can inject the original path if creating
                      the link fails.
                    </p>
                    <p>
                      <span className="font-semibold">Linked Folders:</span>{" "}
                      Choose where linked content is created. Hard links must
                      remain on the same drive or volume, and symbolic links on
                      Windows may require administrator privileges.
                    </p>
                  </React.Fragment>
                ) : (
                  <p>
                    Select a linking mode to configure linked folders and
                    fallback behaviour.
                  </p>
                )}
              </div>
            )}
          </div>
        </section>
      ))}

      {localPathItem && remotePathItem && (
        <section
          data-config-path={[...pathParts, "local_path"].join("/")}
          className="ua-config-client-settings-group overflow-hidden rounded-lg border"
        >
          <div className="ua-config-section-heading border-b px-4 py-2.5">
            <h3 className="text-sm font-semibold">Path Mapping</h3>
          </div>
          <div className="p-4">
            <p className="ua-config-service-description mb-3 text-xs leading-relaxed">
              Map local filesystem paths to their remote or container paths.
              Matching is case-sensitive, and Local and Remote entries must
              remain paired in the same row.
            </p>
            <PathMappingEditor
              localItem={localPathItem}
              remoteItem={remotePathItem}
              pathParts={pathParts}
              onBrowseFolder={onBrowseFolder}
              onValueChange={handleValueChange}
            />
          </div>
        </section>
      )}
    </div>
  );
}

function ApiKeyExpiryStatus({
  tracker,
  apiKey,
  isDraft,
  expiry,
  onStatus,
  renderField,
}) {
  window.UAApiKeyExpiry.useClock();
  const [feedback, setFeedback] = useState(null);
  const [checking, setChecking] = useState(false);
  const requestRef = useRef(null);
  useEffect(() => {
    setFeedback(null);
    setChecking(false);
    return () => requestRef.current?.abort();
  }, [apiKey, isDraft]);

  const check = async () => {
    requestRef.current?.abort();
    const controller = new AbortController();
    requestRef.current = controller;
    setChecking(true);
    setFeedback(null);
    try {
      const response = await apiFetch(`${API_BASE}/tracker_api_key_status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          tracker: tracker.name,
          api_key: apiKey,
          refresh: true,
        }),
      });
      const data = await response.json();
      if (controller.signal.aborted) return;
      if (!response.ok || !data.success)
        throw new Error(data.error || "API key check failed.");
      onStatus(data.expiry);
      setFeedback({ message: data.message, error: false });
    } catch (error) {
      if (!controller.signal.aborted)
        setFeedback({
          message: error.message || "API key check failed.",
          error: true,
        });
    } finally {
      if (!controller.signal.aborted) setChecking(false);
    }
  };
  const state = apiKeyExpiryState(expiry);
  const tone =
    state === "expired"
      ? "text-red-500"
      : state === "expiring"
        ? "text-amber-500"
        : "ua-config-service-description";
  const details = [
    apiKeyExpiryLabel(expiry),
    expiry?.checked_at &&
      `Last checked ${new Date(expiry.checked_at).toLocaleString()}`,
    feedback?.message,
    isDraft &&
      "Checking uses your draft key. Save Config to use it for uploads.",
    !apiKey &&
      "Checks the key supplied by your saved Prowlarr connection, if available.",
  ]
    .filter(Boolean)
    .join("\n");
  return (
    <div className="space-y-2">
      {renderField(
        <button
          type="button"
          className="ua-config-service-action flex shrink-0 items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-semibold disabled:opacity-50"
          disabled={checking}
          aria-label={checking ? "Checking API key" : "Check API key"}
          title={
            isDraft
              ? "Check draft API key"
              : !apiKey
                ? "Check Prowlarr API key"
                : "Check API key"
          }
          onClick={check}
        >
          {checking && (
            <LucideIcon name="loader-circle" className="h-3 w-3 animate-spin" />
          )}
          {checking ? "Checking…" : "Check"}
        </button>,
        <div
          className={`ml-auto min-w-0 max-w-full text-xs ${tone}`}
          role="status"
          aria-label="API key status"
        >
          <Tooltip content={details}>
            <span
              tabIndex={0}
              aria-label={details}
              className="inline-flex items-center gap-1 border-b border-dotted border-current"
            >
              {isDraft && "Draft · "}
              {feedback && !feedback.error && (
                <>
                  <LucideIcon name="check" className="h-3 w-3" />
                  Accepted ·
                </>
              )}
              {apiKeyExpiryLabel(expiry, true)}
            </span>
          </Tooltip>
        </div>,
      )}
      {feedback?.error && (
        <p className="text-xs text-red-500" role="alert">
          {feedback.message}
        </p>
      )}
    </div>
  );
}

function TrackerDefaultOverrides({
  items,
  locked = false,
  pathParts,
  isDarkMode,
  pendingChanges,
  onValueChange,
}) {
  const drafts = React.useContext(OverrideDraftContext);
  const defaults = React.useContext(TrackerDefaultValuesContext);
  const [isOpen, setIsOpen] = useState(false);
  const searchTarget = React.useContext(ConfigSearchTargetContext);
  useEffect(() => {
    const isTarget = (item) =>
      searchTarget?.paths[0] === [...pathParts, item.key].join("/");
    if (items.some(isTarget)) setIsOpen(true);
  }, [searchTarget]);
  const { fieldState, updateField, coerceFieldValue, setFieldEnabled } =
    window.UATrackerDefaultOverrides.createEditor({
      pathParts,
      defaults,
      pendingChanges,
      drafts: drafts.current,
      onValueChange,
    });
  const activeCount = items.filter((item) => fieldState(item).enabled).length;
  // Injection Delay is not a description setting.
  const isLocked = (item) => locked && item.key !== "inject_delay";
  const unlockedItems = items.filter((item) => !isLocked(item));
  const groups = [
    {
      title: "Images & Screenshots",
      keys: [
        "add_logo",
        "logo_size",
        "thumbnail_size",
        "screens_per_row",
        "multiScreens",
        "pack_thumb_size",
        "add_bluray_link",
        "use_bluray_images",
        "bluray_image_size",
        "add_audio_spectrogram",
        "add_dynamic_hdr_plot",
      ],
    },
    {
      title: "Description Text",
      keys: [
        "episode_overview",
        "custom_description_header",
        "screenshot_header",
        "disc_menu_header",
        "audio_spectrogram_header",
        "dynamic_hdr_plot_header",
        "tonemapped_header",
        "custom_signature",
        "custom_header",
        "custom_footer",
        "mediainfo_header",
        "user_description",
      ],
    },
    {
      title: "Limits & Injection",
      keys: ["charLimit", "fileLimit", "processLimit", "inject_delay"],
    },
  ];
  const itemByKey = new Map(items.map((item) => [item.key, item]));

  return (
    <section
      className="ua-config-accordion overflow-hidden rounded-xl border"
      data-open={isOpen ? "true" : "false"}
    >
      <button
        type="button"
        onClick={() => setIsOpen((open) => !open)}
        className="ua-config-accordion-trigger flex w-full items-center justify-between gap-4 px-4 py-3 text-left"
        aria-expanded={isOpen}
      >
        <span className="min-w-0">
          <span className="block text-sm font-semibold">
            Tracker-Specific DEFAULT Overrides
          </span>
          <span className="ua-config-service-description mt-1 block text-xs font-normal">
            {locked
              ? "Description settings are not used while Standard Description is on."
              : activeCount > 0
                ? `${activeCount} ${activeCount === 1 ? "field overrides" : "fields override"} DEFAULT. All others inherit.`
                : "All fields inherit DEFAULT settings."}
          </span>
        </span>
        <span className="ua-config-service-action shrink-0 text-xs font-medium">
          {isOpen ? "Hide" : "Show"}
        </span>
      </button>
      {isOpen && (
        <div className="ua-config-accordion-panel space-y-5 border-t p-4">
          {locked && (
            <p className="ua-config-service-description text-xs leading-relaxed">
              Standard Description is on, so the description settings are not
              used. Turn it off to use them.
            </p>
          )}
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <p className="ua-config-service-description min-w-0 flex-1 text-xs leading-relaxed">
              Tick a field to override DEFAULT for this tracker. Untick it to
              restore inheritance when you save. Matching release group
              overrides still take priority for description text.
            </p>
            <div className="flex shrink-0 items-center justify-end gap-2">
              <button
                type="button"
                className="ua-config-service-action rounded-md border px-2.5 py-1.5 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-50"
                aria-label={`Enable all DEFAULT overrides for ${pathParts[1]}`}
                disabled={unlockedItems.every(
                  (item) => fieldState(item).enabled,
                )}
                onClick={() =>
                  unlockedItems.forEach((item) => setFieldEnabled(item, true))
                }
              >
                Enable all
              </button>
              <button
                type="button"
                className="ua-config-service-action rounded-md border px-2.5 py-1.5 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-50"
                aria-label={`Disable all DEFAULT overrides for ${pathParts[1]}`}
                disabled={unlockedItems.every(
                  (item) => !fieldState(item).enabled,
                )}
                onClick={() =>
                  unlockedItems.forEach((item) => setFieldEnabled(item, false))
                }
              >
                Disable all
              </button>
            </div>
          </div>
          {groups.map((group) => {
            const groupItems = group.keys
              .map((key) => itemByKey.get(key))
              .filter(Boolean);
            if (!groupItems.length) return null;
            return (
              <section key={group.title} className="space-y-3">
                <h4 className="ua-config-section-heading border-b py-1 text-xs font-semibold">
                  {group.title}
                </h4>
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
                  {groupItems.map((item) => {
                    const state = fieldState(item);
                    const itemLocked = isLocked(item);
                    const label = formatConfigFieldLabel(item.key, pathParts);
                    const helpText = getConfigHelpText(item, pathParts);
                    const displayValue = state.enabled
                      ? state.value
                      : state.inherited;
                    // Pending numeric edits arrive as strings from ConfigLeaf.
                    // Retain the field type so booleans keep their toggle control.
                    const coerceValue = (value) =>
                      coerceFieldValue(item, value);
                    return (
                      <div
                        key={item.key}
                        className="flex min-w-0 flex-col gap-2"
                      >
                        <div className="flex items-center gap-2">
                          <label className="flex min-w-0 cursor-pointer items-center gap-2 text-sm font-medium">
                            <input
                              type="checkbox"
                              checked={state.enabled}
                              disabled={itemLocked}
                              aria-label={`Override ${label} for ${pathParts[1]}`}
                              className="ua-theme-checkbox h-4 w-4 shrink-0"
                              onChange={(event) =>
                                setFieldEnabled(item, event.target.checked)
                              }
                            />
                            <span>{label}</span>
                          </label>
                          {helpText && (
                            <Tooltip content={helpText}>
                              <InfoIcon className="ua-config-service-description h-4 w-4 shrink-0" />
                            </Tooltip>
                          )}
                        </div>
                        <fieldset
                          disabled={!state.enabled || itemLocked}
                          className={`min-w-0 ${state.enabled && !itemLocked ? "" : "opacity-50"}`}
                        >
                          <ConfigLeaf
                            item={{ ...item, value: coerceValue(displayValue) }}
                            pathParts={pathParts}
                            isDarkMode={isDarkMode}
                            fullWidth={true}
                            hideLabel={true}
                            hideHelp={true}
                            onValueChange={(_path, value) =>
                              updateField(item, coerceValue(value))
                            }
                          />
                        </fieldset>
                        <span className="ua-config-service-description text-xs">
                          {state.enabled
                            ? "Overrides DEFAULT"
                            : "Inherits DEFAULT"}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </section>
  );
}

function TrackerSettings({
  items,
  pathParts,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  torrentClients,
  pendingChanges,
  tracker,
  apiKeyExpiry,
  onApiKeyStatus,
  onValueChange,
}) {
  const releaseGroupOverrides = (items || []).find(
    (item) => item.key === "tag_overrides",
  );
  const editableItems = (items || []).filter(
    (item) => item.key !== "tag_overrides",
  );
  const itemByKey = new Map(editableItems.map((item) => [item.key, item]));
  const overrideItems = editableItems.filter((item) =>
    trackerDefaultOverrideKeys.has(item.key),
  );
  const standardDescriptionItem = itemByKey.get("standard_description");
  const standardDescriptionChange = pendingChanges?.get(
    [...pathParts, "standard_description"].join("/"),
  );
  const standardDescriptionValue = standardDescriptionChange
    ? standardDescriptionChange.value
    : standardDescriptionItem?.value;
  const overridesLocked =
    Boolean(standardDescriptionItem) &&
    String(standardDescriptionValue ?? true)
      .trim()
      .toLowerCase() !== "false";
  const groupDefinitions = [
    {
      id: "authentication",
      title: "Authentication & Connection",
      keys: [
        "api_key",
        "torznab_api_key",
        "announce_url",
        "my_announce_url",
        "username",
        "password",
        "passkey",
        "cookie_file",
        "cookies",
        "ApiUser",
        "bhd_rss_key",
        "bioma_api_key",
        "image_host_api_key",
        "ptgen_api",
        "base_url",
        "api_url",
        "url",
        "user_id",
        "login_question",
        "login_answer",
      ],
    },
    {
      id: "upload",
      title: "Upload Preferences",
      keys: [
        "anon",
        "featured",
        "doubleup",
        "sticky",
        "modq",
        "force_rehost_images",
        "exclusive",
        "refundable",
        "draft",
        "draft_default",
        "uploader_status",
        "uploader_name",
        "show_group_if_anon",
        "double_upload_until",
        "freeleech_until",
        "api_upload",
      ],
    },
    {
      id: "validation",
      title: "Search & Validation",
      keys: [
        "use_for_search",
        "check_for_rules",
        "check_requests",
        "daily_api_hit_limit",
        "max_retries",
        "allow_ext_subtitles",
        "internal_dupe_exemption",
        "full_mediainfo",
        "force_data",
        "filebrowser",
        "image_count",
      ],
    },
    {
      id: "description",
      title: "Tracker Description Options",
      keys: [
        "standard_description",
        "custom_layout",
        "img_rehost",
        "add_web_source_to_desc",
      ],
    },
    {
      id: "metadata",
      title: "Naming & Metadata",
      keys: [
        "use_metadata_name",
        "use_spanish_title",
        "use_german_title",
        "use_italian_title",
        "resolve_language",
      ],
    },
    {
      id: "advanced",
      title: "Advanced",
      keys: ["cli_alias", "link_dir_name", "channel", "trackers"],
    },
  ];
  const groupedKeys = new Set(groupDefinitions.flatMap((group) => group.keys));
  const groups = groupDefinitions
    .map((group) => ({
      ...group,
      items: group.keys.map((key) => itemByKey.get(key)).filter(Boolean),
    }))
    .filter((group) => group.items.length > 0);
  const additionalItems = editableItems.filter(
    (item) =>
      !groupedKeys.has(item.key) && !trackerDefaultOverrideKeys.has(item.key),
  );
  if (additionalItems.length > 0) {
    groups.push({
      id: "additional",
      title: "Additional Settings",
      items: additionalItems,
    });
  }

  return (
    <div className="space-y-4">
      {groups.map((group) => (
        <section
          key={group.id}
          className="ua-config-client-settings-group overflow-hidden rounded-lg border"
        >
          <div className="ua-config-section-heading border-b px-4 py-2.5">
            <h3 className="text-sm font-semibold">{group.title}</h3>
          </div>
          <div className="p-4">
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
              {group.items.map((item) => {
                const renderField = (inputAction, labelStatus) => (
                  <ConfigLeaf
                    item={item}
                    pathParts={pathParts}
                    isDarkMode={isDarkMode}
                    fullWidth={true}
                    hideHelp={TRACKER_HELP_NOTE_KEYS.has(item.key)}
                    allImageHosts={allImageHosts}
                    usedImageHosts={usedImageHosts}
                    torrentClients={torrentClients}
                    onValueChange={onValueChange}
                    inputAction={inputAction}
                    labelStatus={labelStatus}
                  />
                );
                return (
                  <div key={item.key} className="min-w-0">
                    {item.key === "api_key" &&
                    tracker?.api_key_expiry_supported ? (
                      <ApiKeyExpiryStatus
                        renderField={renderField}
                        tracker={tracker}
                        apiKey={String(
                          pendingChanges?.get(
                            [...pathParts, "api_key"].join("/"),
                          )?.value ??
                            item.value ??
                            "",
                        ).trim()}
                        isDraft={pendingChanges?.has(
                          [...pathParts, "api_key"].join("/"),
                        )}
                        expiry={apiKeyExpiry}
                        onStatus={onApiKeyStatus}
                      />
                    ) : (
                      renderField()
                    )}
                  </div>
                );
              })}
            </div>
            {group.items
              .filter((item) => TRACKER_HELP_NOTE_KEYS.has(item.key))
              .map((item) => {
                const helpText = getConfigHelpText(item, pathParts);
                return helpText ? (
                  <p
                    key={item.key}
                    className="ua-config-service-description mt-3 whitespace-pre-wrap break-words text-xs leading-relaxed"
                  >
                    <span className="font-semibold">
                      {formatConfigFieldLabel(item.key, pathParts)}:
                    </span>{" "}
                    {item.key === "announce_url"
                      ? renderAnnounceUrlHelpText(helpText)
                      : helpText}
                  </p>
                ) : null;
              })}
          </div>
        </section>
      ))}
      {overrideItems.length > 0 && (
        <TrackerDefaultOverrides
          items={overrideItems}
          locked={overridesLocked}
          pathParts={pathParts}
          isDarkMode={isDarkMode}
          pendingChanges={pendingChanges}
          onValueChange={onValueChange}
        />
      )}
      {releaseGroupOverrides && (
        <ReleaseGroupOverrides
          item={releaseGroupOverrides}
          pathParts={pathParts}
          trackerItems={editableItems}
          pendingChanges={pendingChanges}
          pendingValue={
            pendingChanges?.get(
              [...pathParts, releaseGroupOverrides.key].join("/"),
            )?.value
          }
          onValueChange={onValueChange}
        />
      )}
    </div>
  );
}

function DatabaseLinkImagesSettings({
  items,
  pathParts,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  torrentClients,
  onValueChange,
}) {
  const itemByKey = new Map((items || []).map((item) => [item.key, item]));
  const groups = [
    {
      id: "film-tv",
      title: "Film & TV Databases",
      keys: ["imdb_75", "tmdb_75", "tvdb_75", "tvmaze_75"],
    },
    {
      id: "anime",
      title: "Anime Databases",
      keys: ["mal_75"],
    },
  ]
    .map((group) => ({
      ...group,
      items: group.keys.map((key) => itemByKey.get(key)).filter(Boolean),
    }))
    .filter((group) => group.items.length > 0);
  const groupedKeys = new Set(groups.flatMap((group) => group.keys));
  const additionalItems = (items || []).filter(
    (item) => !groupedKeys.has(item.key),
  );
  if (additionalItems.length > 0) {
    groups.push({
      id: "additional",
      title: "Additional Database Images",
      items: additionalItems,
    });
  }

  return (
    <div className="space-y-4">
      <div className="ua-config-state-panel rounded-xl border p-4 text-sm">
        These URLs point to database icons used in AlphaRatio and TVChaosUK
        descriptions. They are not image-host API keys and normally do not need
        to be changed.
      </div>
      {groups.map((group) => (
        <section
          key={group.id}
          className="ua-config-section overflow-hidden rounded-xl border"
        >
          <div className="ua-config-section-heading border-b px-4 py-3">
            <h2 className="text-sm font-semibold">{group.title}</h2>
          </div>
          <div className="ua-config-section-panel grid grid-cols-1 gap-4 p-4 md:grid-cols-2">
            {group.items.map((item) => (
              <ConfigLeaf
                key={item.key}
                item={item}
                pathParts={pathParts}
                isDarkMode={isDarkMode}
                fullWidth={true}
                allImageHosts={allImageHosts}
                usedImageHosts={usedImageHosts}
                torrentClients={torrentClients}
                onValueChange={onValueChange}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

function DescriptionImagesSection({
  section,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  torrentClients,
  onValueChange,
}) {
  return (
    <section className="ua-config-section overflow-hidden rounded-xl border">
      <div className="ua-config-section-heading border-b px-4 py-3">
        <h2 className="text-sm font-semibold">
          Tracker Database Icons (AlphaRatio &amp; TVChaosUK)
        </h2>
      </div>
      <div className="ua-config-section-panel p-4">
        <DatabaseLinkImagesSettings
          items={section.items}
          pathParts={[section.section]}
          isDarkMode={isDarkMode}
          allImageHosts={allImageHosts}
          usedImageHosts={usedImageHosts}
          torrentClients={torrentClients}
          onValueChange={onValueChange}
        />
      </div>
    </section>
  );
}

function TrackerManager({
  requestedTracker,
  onSavedApiKeyStatus,
  items,
  defaultTrackersItem,
  trackerView,
  trackerCatalog,
  pendingChanges = new Map(),
  pathParts,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  expandedGroups,
  toggleGroup,
  torrentClients,
  onRemoveTracker,
  onUndoRemoveTracker,
  onRefreshTrackerCatalog = async () => {},
  onValueChange,
}) {
  const trackerItems = items || [];
  const trackerItemByName = new Map(
    trackerItems.map((item) => [String(item.key).toUpperCase(), item]),
  );
  const pendingTrackerValues = new Map();
  for (const update of pendingChanges.values()) {
    if (
      Array.isArray(update.path) &&
      update.path.length >= 3 &&
      String(update.path[0]).toUpperCase() === "TRACKERS"
    ) {
      const trackerName = String(update.path[1]).toUpperCase();
      if (!pendingTrackerValues.has(trackerName)) {
        pendingTrackerValues.set(trackerName, new Map());
      }
      pendingTrackerValues
        .get(trackerName)
        .set(String(update.path[2]), update.value);
    }
  }
  const normalizeTrackers = (value) =>
    String(value || "")
      .split(",")
      .map((tracker) => tracker.trim().toUpperCase())
      .filter(Boolean);
  const originalDefaults = normalizeTrackers(defaultTrackersItem.value);
  const originalDefaultSet = new Set(originalDefaults);
  const originalDefaultValue = defaultTrackersItem.value;
  const [selectedDefaults, setSelectedDefaults] = useState(originalDefaults);
  const [trackerQuery, setTrackerQuery] = useState("");
  const [destinationFilter, setDestinationFilter] = useState("all");
  const [categoryFilter, setCategoryFilter] = useState("all");
  const [trackerStatuses, setTrackerStatuses] = useState({});
  const [isCheckingTrackerStatuses, setIsCheckingTrackerStatuses] =
    useState(false);
  const [trackerStatusError, setTrackerStatusError] = useState("");
  const [expandedTrackerStatusDetails, setExpandedTrackerStatusDetails] =
    useState(new Set());
  const [refreshingSetupTracker, setRefreshingSetupTracker] = useState("");
  const [setupRefreshFeedback, setSetupRefreshFeedback] = useState(null);
  const [apiKeyChecks, setApiKeyChecks] = useState({});
  useEffect(() => setApiKeyChecks({}), [trackerCatalog]);
  const focusedRequest = useRef(null);
  useEffect(() => {
    if (!requestedTracker) return;
    setTrackerQuery("");
    setDestinationFilter("all");
    setCategoryFilter("all");
  }, [requestedTracker]);
  useEffect(() => {
    if (
      !requestedTracker ||
      requestedTracker.skipFocus ||
      focusedRequest.current === requestedTracker
    )
      return;
    const frame = window.requestAnimationFrame(() => {
      const card = document.getElementById(
        `tracker-settings-${requestedTracker.name}`,
      );
      if (!card) return;
      const field = document.getElementById(
        `TRACKERS--${requestedTracker.name}--api_key`,
      );
      (field || card).scrollIntoView({ block: "center" });
      // Focusing the field itself would reveal/clear its redacted placeholder.
      (field?.nextElementSibling || card.querySelector("button"))?.focus({
        preventScroll: true,
      });
      focusedRequest.current = requestedTracker;
    });
    return () => window.cancelAnimationFrame(frame);
  }, [
    requestedTracker,
    trackerView,
    trackerCatalog,
    expandedGroups,
    trackerQuery,
    destinationFilter,
    categoryFilter,
  ]);

  const trackerApiKey = (tracker) => {
    const name = String(tracker.name).toUpperCase();
    const saved = trackerItemByName
      .get(name)
      ?.children?.find((item) => item.key === "api_key")?.value;
    return String(
      pendingTrackerValues.get(name)?.get("api_key") ?? saved ?? "",
    ).trim();
  };
  const trackerCliAliases = (tracker) => {
    const name = String(tracker.name).toUpperCase();
    const saved = trackerItemByName
      .get(name)
      ?.children?.find((item) => item.key === "cli_alias")?.value;
    // Keep the saved alias searchable while editing so its open card stays
    // visible. After saving, the refreshed config supplies only the new alias.
    return [saved, pendingTrackerValues.get(name)?.get("cli_alias")];
  };
  const trackerExpiry = (tracker) => {
    const name = String(tracker.name).toUpperCase();
    const check = apiKeyChecks[name];
    if (check?.apiKey === trackerApiKey(tracker)) return check.expiry;
    if (pendingTrackerValues.get(name)?.has("api_key")) return null;
    return tracker.api_key_expiry;
  };

  useEffect(() => {
    setSelectedDefaults(normalizeTrackers(defaultTrackersItem.value));
  }, [defaultTrackersItem.value]);

  const defaultTrackersPathKey = [...pathParts, "default_trackers"].join("/");
  useEffect(() => {
    const resetDefaultTrackers = (event) => {
      if (String(event.detail?.pathKey) === defaultTrackersPathKey) {
        setSelectedDefaults(normalizeTrackers(defaultTrackersItem.value));
      }
    };
    window.addEventListener(CONFIG_FIELD_RESET_EVENT, resetDefaultTrackers);
    return () =>
      window.removeEventListener(
        CONFIG_FIELD_RESET_EVENT,
        resetDefaultTrackers,
      );
  }, [defaultTrackersItem.value, defaultTrackersPathKey]);

  useEffect(() => {
    setTrackerQuery("");
    setDestinationFilter("all");
    setCategoryFilter("all");
  }, [trackerView]);

  useEffect(() => {
    if (!window.loadUATrackerStatuses) return undefined;
    let cancelled = false;
    window
      .loadUATrackerStatuses()
      .then((payload) => {
        if (!cancelled) setTrackerStatuses(payload.statuses || {});
      })
      .catch(() => {
        // Cached status is optional; a manual check can surface any error.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const recheckTrackerSetup = async (trackerName) => {
    if (refreshingSetupTracker) return;
    setRefreshingSetupTracker(trackerName);
    setSetupRefreshFeedback(null);
    try {
      await onRefreshTrackerCatalog();
      setSetupRefreshFeedback({
        trackerName,
        type: "success",
        text: "Setup requirements refreshed.",
      });
    } catch (error) {
      setSetupRefreshFeedback({
        trackerName,
        type: "error",
        text: error?.message || "Unable to refresh setup requirements.",
      });
    } finally {
      setRefreshingSetupTracker("");
    }
  };

  const fallbackNames = getAvailableTrackers(defaultTrackersItem).map((name) =>
    String(name).toUpperCase(),
  );
  const rawCatalogEntries =
    trackerCatalog?.trackers?.length > 0
      ? trackerCatalog.trackers
      : fallbackNames.map((name) => ({
          name,
          display_name: getTrackerDisplayName(name),
          base_url: "",
          favicon: "",
          configured: selectedDefaults.includes(name),
        }));
  const catalogEntries = rawCatalogEntries.map((tracker) => ({
    ...tracker,
    destination_type: getTrackerDestinationType(tracker),
  }));
  const catalogByName = new Map(
    catalogEntries.map((tracker) => [
      String(tracker.name).toUpperCase(),
      tracker,
    ]),
  );
  const displayName = (name) =>
    catalogByName.get(name)?.display_name || getTrackerDisplayName(name);
  const sortedEntries = catalogEntries
    .slice()
    .sort((left, right) =>
      String(left.display_name || left.name).localeCompare(
        String(right.display_name || right.name),
      ),
    );
  const defaultEntries = selectedDefaults.map(
    (name) =>
      catalogByName.get(name) || {
        name,
        display_name: getTrackerDisplayName(name),
        base_url: "",
        favicon: "",
        configured: true,
      },
  );
  const configuredEntries = sortedEntries.filter(
    (tracker) => tracker.configured,
  );
  const availableEntries = sortedEntries.filter(
    (tracker) => !tracker.configured,
  );
  const addableDefaultEntries = sortedEntries.filter((tracker) => {
    const name = String(tracker.name).toUpperCase();
    return (
      (tracker.configured || name === "MANUAL") &&
      !selectedDefaults.includes(name)
    );
  });

  const queueDefaultTrackers = (nextTrackers) => {
    setSelectedDefaults(nextTrackers);
    onValueChange([...pathParts, "default_trackers"], nextTrackers.join(", "), {
      originalValue: originalDefaultValue,
      isSensitive: false,
      isRedacted: false,
      readOnly: false,
    });
  };

  const addDefaultTracker = (trackerName) => {
    const normalized = String(trackerName || "").toUpperCase();
    if (!normalized || selectedDefaults.includes(normalized)) return;
    queueDefaultTrackers([...selectedDefaults, normalized]);
  };

  const removeDefaultTracker = (trackerName) => {
    const normalized = String(trackerName || "").toUpperCase();
    queueDefaultTrackers(
      selectedDefaults.filter((tracker) => tracker !== normalized),
    );
  };

  const checkTrackerStatuses = async (trackerNames) => {
    if (!window.checkUATrackerStatuses || trackerNames.length === 0) return;
    setIsCheckingTrackerStatuses(true);
    setTrackerStatusError("");
    try {
      const payload = await window.checkUATrackerStatuses(trackerNames);
      setTrackerStatuses((current) => ({
        ...current,
        ...(payload.statuses || {}),
      }));
    } catch (error) {
      setTrackerStatusError(
        error?.message || "The tracker status check failed.",
      );
    } finally {
      setIsCheckingTrackerStatuses(false);
    }
  };

  const toggleTrackerStatusDetails = (trackerName) => {
    setExpandedTrackerStatusDetails((current) => {
      const next = new Set(current);
      if (next.has(trackerName)) next.delete(trackerName);
      else next.add(trackerName);
      return next;
    });
  };

  const trackerStatusBadge = (label, tone = "neutral") => (
    <span
      key={label}
      className="ua-config-tracker-status rounded-full border px-2 py-0.5 text-[0.68rem] font-semibold"
      data-tone={tone}
    >
      {label}
    </span>
  );

  const trackerIdentity = (
    tracker,
    statuses = [],
    showHealth = false,
    showDestinationType = false,
  ) => {
    const name = String(tracker.name).toUpperCase();
    const destinationType = getTrackerDestinationType(tracker);
    const categoryLabels = getTrackerCategories(tracker).map(
      (category) => category.label,
    );
    const trackerStatus = trackerStatuses[name] || {
      state: "not_checked",
      message: "Not checked yet.",
    };
    const trackerStatusText = window.getUATrackerStatusText
      ? window.getUATrackerStatusText(trackerStatus)
      : "Not checked";
    const visibleStatuses =
      tracker.credential_source === "prowlarr" &&
      !statuses.some((status) => status.label === "Prowlarr")
        ? [...statuses, { label: "Prowlarr", tone: "accent" }]
        : [...statuses];
    const expiry = trackerExpiry(tracker);
    const expiryState = apiKeyExpiryState(expiry);
    if (expiryState === "expired" || expiryState === "expiring") {
      visibleStatuses.push({
        label:
          expiryState === "expired"
            ? "API key expired"
            : "API key expires soon",
        tone: expiryState === "expired" ? "danger" : "warning",
      });
    }
    return (
      <span className="flex min-w-0 items-center gap-3">
        <span className="ua-config-tracker-icon flex h-9 w-9 shrink-0 items-center justify-center overflow-hidden rounded-lg border">
          {tracker.favicon ? (
            <img
              src={tracker.favicon}
              alt=""
              className="h-full w-full object-contain p-1"
            />
          ) : (
            <span className="text-xs font-bold">{name.slice(0, 2)}</span>
          )}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="min-w-0 truncate text-sm font-semibold">
              {tracker.display_name || getTrackerDisplayName(name)}
            </span>
            {showHealth && (
              <span
                className="ua-tracker-health-dot"
                data-state={
                  trackerStatus.stale
                    ? "not_checked"
                    : trackerStatus.state || "not_checked"
                }
                role="img"
                aria-label={trackerStatusText}
                title={trackerStatusText}
              />
            )}
            {visibleStatuses.length > 0 && (
              <span className="flex flex-wrap gap-1.5">
                {visibleStatuses.map((status) =>
                  trackerStatusBadge(status.label, status.tone),
                )}
              </span>
            )}
          </span>
          {showDestinationType && (
            <span className="ua-config-service-description block min-w-0 text-xs leading-5">
              <span className="font-semibold">
                {destinationType === "usenet" ? "Usenet" : "Torrent"}
              </span>
              {categoryLabels.length > 0 && (
                <React.Fragment>
                  <span aria-hidden="true"> · </span>
                  <span>{categoryLabels.join(" · ")}</span>
                </React.Fragment>
              )}
            </span>
          )}
        </span>
      </span>
    );
  };

  const trackerStatusPanel = (statusEntries) => {
    const uniqueEntries = Array.from(
      new Map(
        statusEntries.map((tracker) => [
          String(tracker.name).toUpperCase(),
          tracker,
        ]),
      ).values(),
    );
    const targetNames = uniqueEntries
      .filter((tracker) => tracker.base_url)
      .map((tracker) => String(tracker.name).toUpperCase());
    const relevantStatuses = Object.fromEntries(
      uniqueEntries
        .map((tracker) => String(tracker.name).toUpperCase())
        .filter((name) => trackerStatuses[name]?.checked_at)
        .map((name) => [name, trackerStatuses[name]]),
    );
    const issueEntries = uniqueEntries.filter((tracker) => {
      const status = trackerStatuses[String(tracker.name).toUpperCase()];
      return (
        !status?.stale &&
        (status?.state === "issue" || status?.state === "unavailable")
      );
    });
    const checkedAge = window.formatUATrackerStatusAge
      ? window.formatUATrackerStatusAge(relevantStatuses)
      : "Not checked";

    return (
      <React.Fragment>
        <div className="ua-config-tracker-health-controls flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3">
          <div>
            <p className="text-sm font-semibold">Tracker availability</p>
            <p className="ua-config-service-description mt-0.5 text-xs">
              Advisory website checks only — no credentials or uploads are used.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <span className="ua-config-service-description text-xs">
              {checkedAge}
            </span>
            <button
              type="button"
              className="ua-config-tracker-default-action rounded-lg border px-3 py-2 text-xs font-semibold"
              disabled={isCheckingTrackerStatuses || targetNames.length === 0}
              onClick={() => checkTrackerStatuses(targetNames)}
            >
              {isCheckingTrackerStatuses ? "Checking…" : "Check tracker status"}
            </button>
          </div>
        </div>
        {trackerStatusError && (
          <div
            className="ua-tracker-status-advisory rounded-xl border px-4 py-3 text-sm"
            data-tone="danger"
            role="alert"
          >
            {trackerStatusError}
          </div>
        )}
        {issueEntries.length > 0 && (
          <div className="space-y-2" role="status">
            {issueEntries.map((tracker) => {
              const name = String(tracker.name).toUpperCase();
              const status = trackerStatuses[name];
              const trackerDisplayName =
                tracker.display_name || getTrackerDisplayName(name);
              const summary = window.getUATrackerStatusSummary
                ? window.getUATrackerStatusSummary(trackerDisplayName, status)
                : `${trackerDisplayName} reported an issue`;
              const statusAge = window.formatUATrackerStatusAge
                ? window.formatUATrackerStatusAge({ [name]: status })
                : "Just checked";
              const ageText =
                statusAge === "Just checked"
                  ? "just now"
                  : statusAge.toLowerCase();
              const isExpanded = expandedTrackerStatusDetails.has(name);
              const detailId = `config-tracker-status-details-${name
                .toLowerCase()
                .replace(/[^a-z0-9_-]+/g, "-")}`;
              const checkedAt = window.formatUATrackerStatusTimestamp
                ? window.formatUATrackerStatusTimestamp(status)
                : "";

              return (
                <div
                  key={name}
                  className="ua-tracker-status-advisory ua-tracker-status-warning-row rounded-xl border px-4 py-3 text-sm"
                  data-tone="warning"
                >
                  <div className="flex min-w-0 flex-1 items-start gap-2">
                    <span
                      className="ua-tracker-status-warning-icon"
                      aria-hidden="true"
                    >
                      ⚠
                    </span>
                    <p className="min-w-0 flex-1">
                      <span className="font-semibold">{summary}</span> {ageText}
                      . Verify it before uploading.
                    </p>
                  </div>
                  <div className="ua-tracker-status-warning-actions flex shrink-0 items-center gap-3">
                    <button
                      type="button"
                      className="ua-tracker-status-warning-action"
                      aria-expanded={isExpanded}
                      aria-controls={detailId}
                      onClick={() => toggleTrackerStatusDetails(name)}
                    >
                      {isExpanded ? "Hide details" : "Details"}
                    </button>
                  </div>
                  {isExpanded && (
                    <div
                      id={detailId}
                      className="ua-tracker-status-warning-details"
                    >
                      {status?.message ||
                        "No additional details are available."}
                      {checkedAt ? ` Checked ${checkedAt}.` : ""}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </React.Fragment>
    );
  };

  const trackerSetupState = (tracker, trackerItem) => {
    if (!trackerItem) return { requirements: [], missing: [] };
    const name = String(tracker.name).toUpperCase();
    const fields = new Map(
      (trackerItem.children || []).map((item) => [String(item.key), item]),
    );
    const pendingValues = pendingTrackerValues.get(name) || new Map();
    const optionalSetupKeys = new Set(tracker.optional_setup_keys || []);
    const placeholderPattern =
      /<[^>]+>|\b(?:your|custom|insert|replace|example)\b|\b(?:api[ _-]?user|username|password|passkey)\b/i;
    const isComplete = (item) => {
      const value = pendingValues.has(item.key)
        ? pendingValues.get(item.key)
        : item.value;
      if (value === null || value === undefined || value === false)
        return false;
      if (typeof value !== "string") return true;
      const normalized = value.trim();
      if (!normalized) return false;
      const exampleValue =
        typeof item.example_value === "string" ? item.example_value.trim() : "";
      if (
        exampleValue &&
        normalized === exampleValue &&
        placeholderPattern.test(exampleValue.replace(/[_-]+/g, " "))
      ) {
        return false;
      }
      return true;
    };
    const requirements = [];
    const addRequirement = (id, label, keys, options = {}) => {
      const requirementFields = keys
        .filter((key) => !optionalSetupKeys.has(key))
        .map((key) => fields.get(key))
        .filter(Boolean);
      if (requirementFields.length === 0 && !options.external) return;
      const complete = options.external
        ? Boolean(options.complete)
        : requirementFields.every(isComplete);
      requirements.push({ id, label, complete, note: options.note || "" });
    };

    addRequirement("api", "API credentials", [
      "ApiUser",
      "api_key",
      "torznab_api_key",
    ]);
    const announceKeys = fields.has("announce_url")
      ? fields.has("my_announce_url")
        ? ["announce_url", "my_announce_url"]
        : ["announce_url"]
      : ["my_announce_url"];
    addRequirement("announce", "Announce URL", announceKeys);
    addRequirement("account", "Account credentials", [
      "username",
      "password",
      "passkey",
    ]);
    if (String(tracker.auth_type || "").toLowerCase() === "cookies") {
      addRequirement("cookie", "Cookie file", [], {
        external: true,
        complete: tracker.cookie_configured,
        note: "Cookie files are managed in data/cookies outside this form.",
      });
    }

    return {
      requirements,
      missing: requirements.filter((requirement) => !requirement.complete),
    };
  };

  if (trackerView === "default") {
    return (
      <div className="space-y-4">
        <div className="ua-config-state-panel rounded-xl border p-4 text-sm">
          These trackers are selected automatically when an upload does not
          provide an explicit tracker list.
        </div>
        {trackerStatusPanel([...defaultEntries, ...addableDefaultEntries])}
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          {defaultEntries.map((tracker) => {
            const name = String(tracker.name).toUpperCase();
            return (
              <div
                key={name}
                className="ua-config-tracker-card flex flex-col items-stretch justify-between gap-3 rounded-xl border p-3 sm:flex-row sm:items-center"
              >
                {trackerIdentity(
                  tracker,
                  [{ label: "Default", tone: "accent" }],
                  true,
                  true,
                )}
                <button
                  type="button"
                  className="w-full shrink-0 rounded-lg border border-red-500/40 px-2.5 py-1.5 text-xs font-semibold text-red-500 hover:bg-red-500/10 sm:w-auto"
                  onClick={() => removeDefaultTracker(name)}
                >
                  Remove
                </button>
              </div>
            );
          })}
        </div>
        {defaultEntries.length === 0 && (
          <div className="ua-config-state-panel rounded-xl border p-4 text-sm">
            No default trackers are selected.
          </div>
        )}
        {addableDefaultEntries.length > 0 ? (
          <div className="space-y-3 border-t pt-4">
            <div className="ua-config-state-panel rounded-xl border p-4 text-sm">
              These trackers are available but are not currently selected as
              defaults.
            </div>
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
              {addableDefaultEntries.map((tracker) => {
                const name = String(tracker.name).toUpperCase();
                return (
                  <div
                    key={name}
                    className="ua-config-tracker-card flex flex-col items-stretch justify-between gap-3 rounded-xl border p-3 sm:flex-row sm:items-center"
                  >
                    {trackerIdentity(
                      tracker,
                      tracker.configured
                        ? [{ label: "Configured", tone: "success" }]
                        : [],
                      true,
                      true,
                    )}
                    <button
                      type="button"
                      className="w-full shrink-0 rounded-lg border border-emerald-500/40 px-2.5 py-1.5 text-xs font-semibold text-emerald-500 hover:bg-emerald-500/10 sm:w-auto"
                      onClick={() => addDefaultTracker(name)}
                    >
                      Add
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        ) : (
          <div className="ua-config-state-panel rounded-xl border p-4 text-sm">
            {configuredEntries.length > 0
              ? "All configured trackers are already selected."
              : "Configure a tracker before adding it to your defaults."}
          </div>
        )}
      </div>
    );
  }

  const entries =
    trackerView === "configured" ? configuredEntries : availableEntries;
  const destinationCounts = entries.reduce(
    (counts, tracker) => {
      counts[getTrackerDestinationType(tracker)] += 1;
      return counts;
    },
    { torrent: 0, usenet: 0 },
  );
  const destinationEntries =
    destinationFilter === "all"
      ? entries
      : entries.filter(
          (tracker) => getTrackerDestinationType(tracker) === destinationFilter,
        );
  const categoryEntries =
    categoryFilter === "all"
      ? destinationEntries
      : destinationEntries.filter((tracker) =>
          getTrackerCategories(tracker).some(
            (category) => category.id === categoryFilter,
          ),
        );
  const normalizedTrackerQuery = trackerQuery.trim().toLowerCase();
  const visibleEntries = normalizedTrackerQuery
    ? categoryEntries.filter((tracker) =>
        [
          tracker.name,
          tracker.display_name,
          ...trackerCliAliases(tracker),
          tracker.base_url,
          getTrackerCategories(tracker)
            .map((category) => category.label)
            .join(" "),
        ].some((value) =>
          String(value || "")
            .toLowerCase()
            .includes(normalizedTrackerQuery),
        ),
      )
    : categoryEntries;
  const emptyMessage = normalizedTrackerQuery
    ? "No trackers match that search."
    : categoryFilter !== "all"
      ? "No destinations match the selected type and category filters."
      : destinationFilter !== "all"
        ? destinationFilter === "usenet"
          ? "No Usenet indexers are available in this list."
          : "No torrent trackers are available in this list."
        : trackerView === "configured"
          ? "No configured trackers were detected."
          : "All supported trackers are already configured.";
  const filters = [
    { id: "all", label: "All", count: entries.length },
    { id: "torrent", label: "Torrent", count: destinationCounts.torrent },
    { id: "usenet", label: "Usenet", count: destinationCounts.usenet },
  ];

  return (
    <div className="space-y-4">
      <div className="ua-config-state-panel flex flex-col gap-2 rounded-xl border p-4 text-sm sm:flex-row sm:items-center sm:justify-between sm:gap-4">
        <span>
          {trackerView === "configured"
            ? "Manage tracker credentials, preferences and description overrides."
            : "Open a tracker, enter its required credentials, then save it to make it available for uploads."}
        </span>
        <span className="ua-config-service-description shrink-0 text-sm">
          {normalizedTrackerQuery
            ? `${visibleEntries.length} of ${entries.length}`
            : destinationFilter !== "all" || categoryFilter !== "all"
              ? `${visibleEntries.length} of ${entries.length}`
              : entries.length}{" "}
          {entries.length === 1 ? "tracker" : "trackers"}
        </span>
      </div>

      {trackerView === "configured" && trackerStatusPanel(configuredEntries)}

      {entries.length > 0 && (
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center">
          <div
            className="ua-config-tracker-type-filter flex w-full flex-wrap gap-1 rounded-lg border p-1 lg:w-auto lg:shrink-0"
            role="group"
            aria-label={`Filter ${trackerView} trackers by destination type`}
          >
            {filters.map((filter) => (
              <button
                key={filter.id}
                type="button"
                className="ua-config-tracker-type-filter-button flex-1 rounded-md px-3 py-1.5 text-xs font-semibold lg:flex-none"
                data-active={destinationFilter === filter.id ? "true" : "false"}
                aria-pressed={destinationFilter === filter.id}
                onClick={() => setDestinationFilter(filter.id)}
              >
                {filter.label}
                <span className="ml-1.5 tabular-nums">{filter.count}</span>
              </button>
            ))}
          </div>
          <div className="w-full lg:w-48 lg:shrink-0">
            <label
              htmlFor={`tracker-category-${trackerView}`}
              className="sr-only"
            >
              Filter {trackerView} trackers by supported category
            </label>
            <select
              id={`tracker-category-${trackerView}`}
              value={categoryFilter}
              onChange={(event) => setCategoryFilter(event.target.value)}
              className="ua-config-select w-full rounded-lg border px-3 py-2 text-sm"
            >
              <option value="all">All categories</option>
              {TRACKER_CATEGORY_OPTIONS.map((category) => (
                <option key={category.id} value={category.id}>
                  {category.label}
                </option>
              ))}
            </select>
          </div>
          <div className="relative min-w-0 flex-1">
            <label
              htmlFor={`tracker-search-${trackerView}`}
              className="sr-only"
            >
              Search {trackerView} trackers
            </label>
            <input
              id={`tracker-search-${trackerView}`}
              type="search"
              value={trackerQuery}
              onChange={(event) => setTrackerQuery(event.target.value)}
              placeholder="Search by tracker name, code or CLI alias..."
              className="ua-config-input w-full rounded-lg border px-3 py-2"
            />
          </div>
        </div>
      )}

      {visibleEntries.length === 0 && (
        <div className="ua-config-state-panel rounded-xl border p-5 text-sm">
          {emptyMessage}
        </div>
      )}

      {visibleEntries.map((tracker) => {
        const name = String(tracker.name).toUpperCase();
        const trackerItem = trackerItemByName.get(name);
        const groupKey = [...pathParts, name].join("/");
        const isOpen = expandedGroups.has(groupKey);
        const isDefault = selectedDefaults.includes(name);
        const isDefaultPending = isDefault !== originalDefaultSet.has(name);
        const isRemoving = trackerItem?.source === "removing";
        const isUnsaved = pendingTrackerValues.has(name) || isDefaultPending;
        const statuses = [];
        if (isDefault) statuses.push({ label: "Default", tone: "accent" });
        if (isRemoving) {
          statuses.push({ label: "Removal pending", tone: "danger" });
        } else if (isUnsaved) {
          statuses.push({ label: "Unsaved", tone: "warning" });
        }
        const setupState = trackerSetupState(tracker, trackerItem);
        const hasCookieRequirement = setupState.requirements.some(
          (requirement) => requirement.id === "cookie",
        );
        return (
          <section
            key={name}
            id={`tracker-settings-${name}`}
            data-config-path={groupKey}
            className="ua-config-accordion overflow-hidden rounded-xl border"
            data-open={isOpen ? "true" : "false"}
            data-removing={isRemoving ? "true" : "false"}
          >
            <div className="flex flex-col gap-2 p-2 sm:flex-row sm:items-center">
              <button
                type="button"
                className="ua-config-accordion-trigger flex min-w-0 flex-1 items-center justify-between gap-4 rounded-lg px-2 py-3 text-left"
                onClick={() => toggleGroup(groupKey)}
                aria-expanded={isOpen}
              >
                {trackerIdentity(
                  tracker,
                  statuses,
                  trackerView === "configured",
                  true,
                )}
                <span
                  className="ua-config-accordion-chevron shrink-0 transition-transform"
                  style={{
                    transform: isOpen ? "rotate(90deg)" : "rotate(0deg)",
                  }}
                  aria-hidden="true"
                >
                  <LucideIcon
                    name="chevron-right"
                    className="h-[18px] w-[18px]"
                  />
                </span>
              </button>
              {trackerView === "configured" ? (
                <button
                  type="button"
                  className="ua-config-tracker-default-action w-full shrink-0 rounded-lg border px-3 py-2 text-xs font-semibold sm:w-auto"
                  data-selected={isDefault ? "true" : "false"}
                  disabled={isRemoving}
                  onClick={() =>
                    isDefault
                      ? removeDefaultTracker(name)
                      : addDefaultTracker(name)
                  }
                >
                  {isDefault ? "Remove Default" : "Add to Defaults"}
                </button>
              ) : (
                <button
                  type="button"
                  className="ua-config-tracker-default-action w-full shrink-0 rounded-lg border px-3 py-2 text-xs font-semibold sm:w-auto"
                  onClick={() => toggleGroup(groupKey)}
                >
                  {isOpen ? "Close" : "Configure"}
                </button>
              )}
            </div>
            {isOpen && (
              <div className="ua-config-accordion-panel border-t p-4">
                <div className="ua-config-service-description mb-4 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
                  <span>
                    Tracker code: <code className="font-semibold">{name}</code>
                  </span>
                  {tracker.codebase && (
                    <span className="inline-flex items-center gap-2">
                      <span aria-hidden="true">·</span>
                      <span>
                        Codebase:{" "}
                        <span className="font-semibold">
                          {tracker.codebase}
                        </span>
                      </span>
                    </span>
                  )}
                </div>
                {trackerView === "available" && (
                  <div className="ua-config-state-panel mb-4 rounded-lg border p-4 text-sm">
                    Enter the required authentication details and choose Save
                    Config. Once configured, this tracker will move to
                    Configured Trackers and can be added to your defaults.
                  </div>
                )}
                {setupState.requirements.length > 0 && (
                  <div
                    className="ua-config-tracker-setup mb-4 rounded-lg border p-4"
                    data-complete={
                      setupState.missing.length === 0 ? "true" : "false"
                    }
                  >
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div>
                        <h3 className="text-sm font-semibold">
                          Setup requirements
                        </h3>
                        <p className="ua-config-service-description mt-1 text-xs">
                          Authentication detected from this tracker&apos;s
                          configuration template.
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {setupState.requirements.map((requirement) => (
                          <span
                            key={requirement.id}
                            className="ua-config-tracker-requirement inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-semibold"
                            data-complete={
                              requirement.complete ? "true" : "false"
                            }
                          >
                            <LucideIcon
                              name={
                                requirement.complete ? "circle-check" : "circle"
                              }
                              className="h-3 w-3"
                            />
                            {requirement.label}
                          </span>
                        ))}
                      </div>
                    </div>
                    {setupState.missing.length > 0 && (
                      <p className="ua-config-tracker-setup-warning mt-3 text-sm">
                        Setup may be incomplete. Check:{" "}
                        {setupState.missing
                          .map((requirement) => requirement.label)
                          .join(", ")}
                        .
                      </p>
                    )}
                    {setupState.requirements.some(
                      (requirement) => requirement.note,
                    ) && (
                      <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                        <p className="ua-config-service-description text-xs">
                          {setupState.requirements
                            .filter((requirement) => requirement.note)
                            .map((requirement) => requirement.note)
                            .join(" ")}
                          {hasCookieRequirement
                            ? " After adding or replacing one, select Recheck."
                            : ""}
                        </p>
                        {hasCookieRequirement && (
                          <button
                            type="button"
                            className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-xs font-semibold disabled:cursor-wait disabled:opacity-60"
                            disabled={Boolean(refreshingSetupTracker)}
                            onClick={() => recheckTrackerSetup(name)}
                          >
                            {refreshingSetupTracker === name
                              ? "Rechecking…"
                              : "Recheck"}
                          </button>
                        )}
                      </div>
                    )}
                    {setupRefreshFeedback?.trackerName === name && (
                      <p
                        className={`mt-2 text-xs ${
                          setupRefreshFeedback.type === "error"
                            ? "text-red-500"
                            : "ua-config-service-description"
                        }`}
                        role="status"
                      >
                        {setupRefreshFeedback.text}
                      </p>
                    )}
                  </div>
                )}
                {tracker.base_url && (
                  <a
                    href={tracker.base_url}
                    target="_blank"
                    rel="noreferrer"
                    className="mb-4 inline-block max-w-full break-all text-xs"
                  >
                    {tracker.base_url}
                  </a>
                )}
                {trackerItem ? (
                  <TrackerSettings
                    items={trackerItem.children}
                    pathParts={[...pathParts, trackerItem.key]}
                    isDarkMode={isDarkMode}
                    allImageHosts={allImageHosts}
                    usedImageHosts={usedImageHosts}
                    torrentClients={torrentClients}
                    pendingChanges={pendingChanges}
                    tracker={tracker}
                    apiKeyExpiry={trackerExpiry(tracker)}
                    onApiKeyStatus={(expiry) => {
                      setApiKeyChecks((current) => ({
                        ...current,
                        [name]: { apiKey: trackerApiKey(tracker), expiry },
                      }));
                      if (!pendingTrackerValues.get(name)?.has("api_key")) {
                        onSavedApiKeyStatus?.(name, expiry);
                      }
                    }}
                    onValueChange={onValueChange}
                  />
                ) : (
                  <div className="ua-config-state-panel rounded-lg border p-4 text-sm">
                    No example configuration is available for this tracker.
                  </div>
                )}
                {trackerView === "configured" &&
                  trackerItem?.source === "removing" && (
                    <div className="ua-config-removal-panel mt-5 flex flex-col gap-3 rounded-lg border p-4 sm:flex-row sm:items-center sm:justify-between">
                      <span className="text-sm">
                        This tracker configuration will be removed when you
                        save.
                      </span>
                      <button
                        type="button"
                        className="w-full rounded-lg border px-3 py-2 text-sm font-semibold sm:w-auto"
                        onClick={() => {
                          onUndoRemoveTracker(name);
                          if (trackerItem.wasDefaultBeforeRemoval) {
                            addDefaultTracker(name);
                          }
                        }}
                      >
                        Undo
                      </button>
                    </div>
                  )}
                {trackerView === "configured" &&
                  trackerItem?.source === "config" && (
                    <div className="mt-5 flex justify-end border-t pt-4">
                      <button
                        type="button"
                        className="w-full rounded-lg border border-red-500/50 px-3 py-2 text-sm font-semibold text-red-500 hover:bg-red-500/10 sm:w-auto"
                        onClick={async () => {
                          const confirmed = await showConfirmModal({
                            title: "Remove tracker configuration",
                            message: isDefault
                              ? `Remove the saved configuration for ${displayName(name)} and remove it from your default trackers?${tracker.cookie_configured ? " Its cookie file will not be deleted, so it may remain listed as Configured." : ""}`
                              : `Remove the saved configuration for ${displayName(name)}?${tracker.cookie_configured ? " Its cookie file will not be deleted, so it may remain listed as Configured." : ""}`,
                            confirmLabel: "Remove Configuration",
                          });
                          if (!confirmed) return;
                          onRemoveTracker(name, isDefault);
                          if (isDefault) {
                            removeDefaultTracker(name);
                          }
                        }}
                      >
                        Remove Configuration
                      </button>
                    </div>
                  )}
              </div>
            )}
          </section>
        );
      })}
    </div>
  );
}

function ArrIntegrationSettings({
  service,
  items,
  pathParts,
  pendingChanges,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  torrentClients,
  onValueChange,
}) {
  const prefix = service.toLowerCase();
  const itemByKey = new Map((items || []).map((item) => [item.key, item]));
  const useItem = itemByKey.get(`use_${prefix}`);
  const fieldKeysForIndex = (index) => {
    const suffix = index === 0 ? "" : `_${index}`;
    return [`${prefix}_url${suffix}`, `${prefix}_api_key${suffix}`];
  };
  const optionalIndexes = [1, 2, 3];
  const pendingChangeForKey = (key) =>
    pendingChanges?.get([...pathParts, key].join("/"));
  const isInitiallyConfigured = (index) =>
    fieldKeysForIndex(index).some(
      (key) => itemByKey.get(key)?.source === "config",
    );
  const committedVisibleIndexes = () =>
    optionalIndexes.filter(isInitiallyConfigured);
  const initialVisibleIndexes = () =>
    optionalIndexes.filter(
      (index) =>
        isInitiallyConfigured(index) ||
        fieldKeysForIndex(index).some((key) => pendingChangeForKey(key)),
    );
  const initialPendingRemovalIndexes = () =>
    optionalIndexes.filter((index) => {
      if (!isInitiallyConfigured(index)) return false;
      const changes = fieldKeysForIndex(index)
        .map(pendingChangeForKey)
        .filter(Boolean);
      return (
        changes.length > 0 &&
        changes.every(
          (change) =>
            change.value === null ||
            change.value === undefined ||
            String(change.value).trim() === "",
        )
      );
    });
  const itemSignature = (items || [])
    .map((item) => `${item.key}:${item.source}:${JSON.stringify(item.value)}`)
    .join("|");
  const [visibleIndexes, setVisibleIndexes] = useState(
    () => new Set(initialVisibleIndexes()),
  );
  const [pendingRemovalIndexes, setPendingRemovalIndexes] = useState(
    () => new Set(initialPendingRemovalIndexes()),
  );

  useEffect(() => {
    setVisibleIndexes(new Set(initialVisibleIndexes()));
    setPendingRemovalIndexes(new Set(initialPendingRemovalIndexes()));
  }, [itemSignature]);

  useEffect(() => {
    const arrPathKeys = new Set(
      optionalIndexes.flatMap((index) =>
        fieldKeysForIndex(index).map((key) => [...pathParts, key].join("/")),
      ),
    );
    const resetArrState = (event) => {
      if (!arrPathKeys.has(String(event.detail?.pathKey))) return;
      setVisibleIndexes(new Set(committedVisibleIndexes()));
      setPendingRemovalIndexes(new Set());
    };
    window.addEventListener(CONFIG_FIELD_RESET_EVENT, resetArrState);
    return () =>
      window.removeEventListener(CONFIG_FIELD_RESET_EVENT, resetArrState);
  }, [itemSignature, pathParts.join("/")]);

  const originalFieldValue = (item, index) => {
    if (!item || (index > 0 && item.source !== "config")) return "";
    return item.value === null || item.value === undefined
      ? ""
      : String(item.value);
  };

  const stageFieldValue = (
    item,
    index,
    value,
    isRedacted = false,
    removeKey = false,
  ) => {
    if (!item) return;
    const originalRaw = originalFieldValue(item, index);
    const sensitive = isSensitiveKeyForPath(item.key, pathParts);
    const originalValue =
      sensitive && originalRaw.trim() !== "" ? "<REDACTED>" : originalRaw;
    onValueChange([...pathParts, item.key], value, {
      originalValue,
      isSensitive: sensitive,
      isRedacted,
      readOnly: false,
      removeKey,
    });
  };

  const removeInstance = (index) => {
    if (isInitiallyConfigured(index)) {
      for (const key of fieldKeysForIndex(index)) {
        stageFieldValue(itemByKey.get(key), index, "", false, true);
      }
      setPendingRemovalIndexes((current) => new Set([...current, index]));
      return;
    }
    for (const key of fieldKeysForIndex(index)) {
      stageFieldValue(itemByKey.get(key), index, "");
    }
    setVisibleIndexes((current) => {
      const next = new Set(current);
      next.delete(index);
      return next;
    });
  };

  const undoRemoveInstance = (index) => {
    for (const key of fieldKeysForIndex(index)) {
      const item = itemByKey.get(key);
      const originalRaw = originalFieldValue(item, index);
      const sensitive = isSensitiveKeyForPath(key, pathParts);
      const hasRedactedValue = sensitive && originalRaw.trim() !== "";
      stageFieldValue(
        item,
        index,
        hasRedactedValue ? "<REDACTED>" : originalRaw,
        hasRedactedValue,
      );
    }
    setPendingRemovalIndexes((current) => {
      const next = new Set(current);
      next.delete(index);
      return next;
    });
  };

  const addInstance = () => {
    const nextIndex = optionalIndexes.find(
      (index) => !visibleIndexes.has(index),
    );
    if (nextIndex === undefined) return;
    setVisibleIndexes((current) => new Set([...current, nextIndex]));
  };

  const renderField = (item, index, label) => {
    if (!item) return null;
    const renderedItem =
      index > 0 && item.source !== "config"
        ? { ...item, value: "", example_value: "", help: [] }
        : { ...item, help: [] };
    return (
      <ConfigLeaf
        key={[...pathParts, item.key].join("/")}
        item={renderedItem}
        pathParts={pathParts}
        depth={0}
        isDarkMode={isDarkMode}
        fullWidth={true}
        labelOverride={label}
        allImageHosts={allImageHosts}
        usedImageHosts={usedImageHosts}
        torrentClients={torrentClients}
        onValueChange={onValueChange}
      />
    );
  };

  const renderInstance = (index) => {
    const [urlKey, apiKey] = fieldKeysForIndex(index);
    const urlItem = itemByKey.get(urlKey);
    const apiItem = itemByKey.get(apiKey);
    if (!urlItem || !apiItem) return null;
    const isPrimary = index === 0;
    const instanceNumber = index + 1;
    const isPendingRemoval = pendingRemovalIndexes.has(index);

    return (
      <div
        key={`${prefix}-instance-${instanceNumber}`}
        className="ua-config-state-panel rounded-lg border p-4"
      >
        <div className={isPrimary ? "mb-4" : "mb-3"}>
          <div>
            <h4 className="text-sm font-semibold">
              {isPrimary ? "Primary instance" : `Instance ${instanceNumber}`}
            </h4>
            {isPrimary && (
              <p className="ua-config-service-description mt-1 text-xs">
                Queried first when {service} integration is enabled.
              </p>
            )}
          </div>
        </div>
        {isPendingRemoval ? (
          <div className="ua-config-removal-panel flex flex-col gap-3 rounded-lg border p-4 sm:flex-row sm:items-center sm:justify-between">
            <span className="text-sm">
              {service} instance {instanceNumber} will be removed when you save.
            </span>
            <button
              type="button"
              className="w-full rounded-lg border px-3 py-2 text-sm font-semibold sm:w-auto"
              onClick={() => undoRemoveInstance(index)}
            >
              Undo
            </button>
          </div>
        ) : (
          <div
            className={
              isPrimary
                ? "grid grid-cols-1 gap-4 lg:grid-cols-2"
                : "grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"
            }
          >
            {renderField(urlItem, index, "URL")}
            {renderField(apiItem, index, "API Key")}
            {!isPrimary && (
              <div className="flex lg:h-full lg:flex-col">
                <span
                  className="invisible hidden text-sm font-medium lg:block"
                  aria-hidden="true"
                >
                  Action
                </span>
                <div className="flex w-full lg:mt-2 lg:flex-1 lg:items-center">
                  <button
                    type="button"
                    className="w-full rounded-lg border border-red-500/40 px-3 py-2 text-sm font-semibold text-red-500 hover:bg-red-500/10 lg:w-auto"
                    onClick={() => removeInstance(index)}
                  >
                    Remove
                  </button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  const activeInstanceCount =
    1 + optionalIndexes.filter((index) => visibleIndexes.has(index)).length;
  const canAddInstance = activeInstanceCount < 4;

  return (
    <section className="ua-config-section overflow-hidden rounded-xl border">
      <div className="ua-config-section-heading border-b px-4 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold">{service}</h3>
          <span className="ua-config-client-type rounded-full px-2 py-0.5 text-xs font-semibold">
            ARR
          </span>
        </div>
        <p className="ua-config-service-description mt-1 text-xs">
          Enable {service} to search for {service === "Sonarr" ? "TV" : "movie"}{" "}
          metadata. Each instance requires a URL and API key. UA tries up to
          four configured instances in the order shown.
        </p>
      </div>
      <div className="ua-config-section-panel space-y-4 p-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center">
          {useItem && (
            <div className="max-w-sm">
              <ConfigLeaf
                item={{ ...useItem, help: [] }}
                pathParts={pathParts}
                depth={0}
                isDarkMode={isDarkMode}
                fullWidth={true}
                inlineBooleanLabel={true}
                labelOverride={`Enable ${service}`}
                allImageHosts={allImageHosts}
                usedImageHosts={usedImageHosts}
                torrentClients={torrentClients}
                onValueChange={onValueChange}
              />
            </div>
          )}
          <div className="flex w-full flex-col gap-2 sm:flex-row sm:items-center">
            <span className="ua-config-service-description whitespace-nowrap text-xs">
              {activeInstanceCount} of 4 instances
            </span>
            <button
              type="button"
              className="ua-config-service-action w-full rounded-lg border px-3 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
              onClick={addInstance}
              disabled={!canAddInstance}
              aria-label={`Add ${service} instance`}
            >
              + Add Instance
            </button>
          </div>
        </div>
        {renderInstance(0)}
        {optionalIndexes
          .filter((index) => visibleIndexes.has(index))
          .map(renderInstance)}
      </div>
    </section>
  );
}

function ScreenshotOverlaySettings({
  items,
  pathParts,
  pendingChanges,
  isDarkMode,
  onValueChange,
}) {
  const [showPreview, setShowPreview] = useState(false);
  const previewId = React.useId();
  const overlayKeys = [
    "overlay_frame_number",
    "overlay_frame_type",
    "overlay_timestamp",
    "overlay_tonemapped",
  ];
  const valueFor = (key) => {
    const change = pendingChanges?.get([...pathParts, key].join("/"));
    return change
      ? change.value
      : items.find((item) => item.key === key)?.value;
  };
  const enabled = Boolean(valueFor("frame_overlay"));
  const singleLine = valueFor("overlay_layout") === "single_line";
  const alignRight = valueFor("overlay_position") === "right";
  const sampleLabels = singleLine
    ? [
        ["overlay_frame_number", "Frame 60921"],
        ["overlay_timestamp", "00:42:18.375"],
        ["overlay_frame_type", "I-Frame"],
        ["overlay_tonemapped", "Tonemapped"],
      ]
    : [
        ["overlay_frame_number", "Frame Number: 60921"],
        ["overlay_frame_type", "Frame Type: I"],
        ["overlay_timestamp", "Timestamp: 00:42:18.375"],
        ["overlay_tonemapped", "Tonemapped"],
      ];
  const selectedLabels = enabled
    ? sampleLabels.filter(([key]) => valueFor(key)).map(([, text]) => text)
    : [];
  const lines =
    singleLine && selectedLabels.length
      ? [selectedLabels.join(" • ")]
      : selectedLabels;
  const textSize = Math.max(
    1,
    Math.min(100, Number(valueFor("overlay_text_size")) || 18),
  );
  const renderField = (key) => {
    const item = items.find((entry) => entry.key === key);
    return item ? (
      <ConfigLeaf
        key={key}
        item={{ ...item, value: valueFor(key) }}
        pathParts={pathParts}
        fullWidth={true}
        depth={0}
        isDarkMode={isDarkMode}
        onValueChange={(path, value, meta) =>
          onValueChange(path, value, {
            ...meta,
            originalValue:
              typeof item.value === "number" ? String(item.value) : item.value,
          })
        }
      />
    ) : null;
  };
  const renderChoice = (key, label, choices) => {
    const item = items.find((entry) => entry.key === key);
    if (!item) return null;
    const fieldId = [...pathParts, key].join("--");
    const value = valueFor(key);
    return (
      <div
        key={key}
        data-config-path={[...pathParts, key].join("/")}
        className="space-y-2"
      >
        <label htmlFor={fieldId} className="block text-sm font-semibold">
          {label}
        </label>
        <select
          id={fieldId}
          className="ua-config-select w-full rounded-lg border px-3 py-2 text-sm"
          value={choices.some(([key]) => key === value) ? value : choices[0][0]}
          onChange={(event) =>
            onValueChange([...pathParts, key], event.target.value, {
              originalValue: item.value,
            })
          }
        >
          {choices.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </div>
    );
  };
  return (
    <section className="ua-config-section overflow-hidden rounded-xl border">
      <div className="ua-config-section-heading flex items-center justify-between gap-4 border-b px-4 py-3">
        <div>
          <h3 className="text-sm font-semibold">Screenshot Overlays</h3>
          <p className="ua-config-service-description mt-1 text-xs">
            Place labels at the top of screenshots. Turning overlays off keeps
            your selections.
          </p>
        </div>
        <button
          type="button"
          className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-xs font-semibold"
          aria-expanded={showPreview}
          aria-controls={previewId}
          onClick={() => setShowPreview((visible) => !visible)}
        >
          {showPreview ? "Hide preview" : "Preview"}
        </button>
      </div>
      <div className="ua-config-section-panel space-y-5 p-4">
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
          {renderField("frame_overlay")}
          {renderField("overlay_text_size")}
          {renderChoice(
            "overlay_position",
            "Alignment",
            SCREENSHOT_OVERLAY_CHOICES.overlay_position,
          )}
          {renderChoice(
            "overlay_layout",
            "Layout",
            SCREENSHOT_OVERLAY_CHOICES.overlay_layout,
          )}
        </div>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
          {overlayKeys.map(renderField)}
        </div>
        {showPreview && (
          <figure id={previewId} className="w-full max-w-lg min-w-0">
            <figcaption className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold">Overlay preview</span>
              <span className="ua-config-service-description">
                Sample tonemapped frame
              </span>
            </figcaption>
            <svg
              viewBox="0 0 800 450"
              className="block w-full overflow-hidden rounded-lg border"
              role="img"
              aria-label={`Screenshot preview: ${lines.join(", ") || "no overlay labels"}`}
            >
              <rect width="800" height="450" fill="#334b66" />
              <circle cx="610" cy="112" r="45" fill="#e6c39a" />
              <path
                d="M0 315 210 120 405 320 590 200 800 340V450H0Z"
                fill="#182e42"
              />
              <path d="m147 178 63-58 75 77-69-29-29 22Z" fill="#91a4b2" />
              <path d="M0 358Q220 295 425 372T800 353V450H0Z" fill="#0b202d" />
              <g
                fill="white"
                stroke="black"
                strokeWidth="2"
                paintOrder="stroke"
                fontFamily="sans-serif"
                fontSize={textSize}
                textAnchor={alignRight ? "end" : "start"}
              >
                {lines.map((line, index) => (
                  <text
                    key={line}
                    x={alignRight ? 784 : 16}
                    y={16 + textSize + index * textSize * 1.1}
                  >
                    {line}
                  </text>
                ))}
              </g>
            </svg>
            <p
              className="ua-config-service-description mt-2 text-xs"
              aria-live="polite"
            >
              {!enabled
                ? "Frame overlays are disabled."
                : lines.length
                  ? "Illustrative preview. Text scales with screenshot resolution."
                  : "Choose at least one label to display."}
            </p>
          </figure>
        )}
      </div>
    </section>
  );
}

function ItemList({
  requestedTracker,
  onSavedApiKeyStatus,
  items,
  pathParts,
  depth,
  isDarkMode,
  allImageHosts,
  usedImageHosts,
  fullWidth,
  expandedGroups,
  toggleGroup,
  torrentClients,
  clientSelectionItem,
  routing,
  isSaving,
  trackerView,
  trackerCatalog,
  pendingChanges,
  onAddTorrentClient,
  onRemovePendingTorrentClient,
  onRenameTorrentClient,
  onTestTorrentClient,
  onRemoveTorrentClient,
  onUndoRemoveTorrentClient,
  onRemoveTracker,
  onUndoRemoveTracker,
  onRefreshTrackerCatalog,
  clientTestStates,
  externalToolStatuses,
  externalToolStatusError,
  isCheckingExternalTools,
  onCheckExternalTools,
  onTestProwlarr,
  prowlarrTestState,
  onBrowseFolder,
  onValueChange,
}) {
  // Group items into regular fields and subsections
  const regularItems = [];
  const subsections = [];

  for (const item of items || []) {
    if (item.children && item.children.length) {
      subsections.push(item);
    } else {
      regularItems.push(item);
    }
  }

  // The tracker manager needs the default list separately from tracker blocks.
  const isTrackerConfig = pathParts.includes("TRACKERS") && depth === 0;
  const isTorrentClientsRoot =
    pathParts.includes("TORRENT_CLIENTS") && depth === 0;
  const configuredTorrentClientNames = new Set(
    (torrentClients || []).map((name) => String(name).toLowerCase()),
  );
  const userTorrentClientItems = isTorrentClientsRoot
    ? subsections.filter((item) =>
        ["config", "pending", "renaming", "removing"].includes(item.source),
      )
    : [];
  const configuredTorrentClientItems = isTorrentClientsRoot
    ? userTorrentClientItems.filter((item) =>
        configuredTorrentClientNames.has(String(item.key).toLowerCase()),
      )
    : [];
  let defaultTrackersItem = null;
  if (isTrackerConfig) {
    const idx = regularItems.findIndex((it) => it.key === "default_trackers");
    if (idx >= 0) {
      defaultTrackersItem = regularItems.splice(idx, 1)[0];
    }
  }

  if (isTrackerConfig && defaultTrackersItem) {
    return (
      <TrackerManager
        requestedTracker={requestedTracker}
        onSavedApiKeyStatus={onSavedApiKeyStatus}
        items={subsections}
        defaultTrackersItem={defaultTrackersItem}
        trackerView={trackerView || "default"}
        trackerCatalog={trackerCatalog}
        pendingChanges={pendingChanges}
        pathParts={pathParts}
        isDarkMode={isDarkMode}
        allImageHosts={allImageHosts}
        usedImageHosts={usedImageHosts}
        expandedGroups={expandedGroups}
        toggleGroup={toggleGroup}
        torrentClients={torrentClients}
        onRemoveTracker={onRemoveTracker}
        onUndoRemoveTracker={onUndoRemoveTracker}
        onRefreshTrackerCatalog={onRefreshTrackerCatalog}
        onValueChange={onValueChange}
      />
    );
  }

  if (pathParts[0] === "IMAGES" && depth === 0) {
    return (
      <DatabaseLinkImagesSettings
        items={regularItems}
        pathParts={pathParts}
        isDarkMode={isDarkMode}
        allImageHosts={allImageHosts}
        usedImageHosts={usedImageHosts}
        torrentClients={torrentClients}
        onValueChange={onValueChange}
      />
    );
  }

  // Define known subgroupings for better visual breakdown (screenshots-related)
  const subgroupDefinitions = {
    "HDR Tonemapping": [
      "tone_map",
      "algorithm",
      "desat",
      "use_libplacebo",
      "ffmpeg_is_good",
      "ffmpeg_warmup",
    ],
    "Screenshot Overlays": [
      "frame_overlay",
      "overlay_text_size",
      "overlay_position",
      "overlay_layout",
      "overlay_frame_number",
      "overlay_frame_type",
      "overlay_timestamp",
      "overlay_tonemapped",
    ],
    Headers: [
      "custom_description_header",
      "tonemapped_header",
      "screenshot_header",
    ],
    Signature: ["custom_signature"],
    Sonarr: [
      "use_sonarr",
      "sonarr_url",
      "sonarr_api_key",
      "sonarr_url_1",
      "sonarr_api_key_1",
      "sonarr_url_2",
      "sonarr_api_key_2",
      "sonarr_url_3",
      "sonarr_api_key_3",
    ],
    Radarr: [
      "use_radarr",
      "radarr_url",
      "radarr_api_key",
      "radarr_url_1",
      "radarr_api_key_1",
      "radarr_url_2",
      "radarr_api_key_2",
      "radarr_url_3",
      "radarr_api_key_3",
    ],
  };

  const isImageHostingSection =
    pathParts[0] === "DEFAULT" &&
    regularItems.some((item) => item.key === "img_host_1") &&
    regularItems.some((item) => item.key === "smart_image_host_selection");
  const isScreenshotCaptureProcessingSection =
    pathParts[0] === "DEFAULT" &&
    regularItems.some((item) => item.key === "screens") &&
    regularItems.some((item) => item.key === "ffmpeg_compression");
  const isScreenshotEnhancementsSection =
    pathParts[0] === "DEFAULT" &&
    regularItems.some((item) => item.key === "tone_map") &&
    regularItems.some((item) => item.key === "overlay_frame_number");

  // Partition regularItems into subgroups and an "Other" bucket
  const grouped = {};
  const ungrouped = [];
  if (isImageHostingSection) {
    grouped["Image Hosts"] = [];
    grouped["Image Host API Keys"] = [];
    grouped["Upload Behavior"] = [];
  } else if (isScreenshotCaptureProcessingSection) {
    grouped["Screenshot Capture"] = [];
    grouped["FFmpeg Processing"] = [];
  }
  // Pre-create keys for consistent ordering for other subgroup definitions
  for (const g of Object.keys(subgroupDefinitions)) grouped[g] = [];

  for (const it of regularItems) {
    if (isImageHostingSection) {
      if (it.key && it.key.startsWith && it.key.startsWith("img_host_")) {
        grouped["Image Hosts"].push(it);
      } else if (getImageHostForApiKey(it.key)) {
        grouped["Image Host API Keys"].push(it);
      } else {
        grouped["Upload Behavior"].push(it);
      }
      continue;
    }
    if (isScreenshotCaptureProcessingSection) {
      if (
        [
          "screens",
          "cutoff_screens",
          "scale_screenshots_for_par",
          "scale_dvd_screenshots_for_par",
        ].includes(it.key)
      ) {
        grouped["Screenshot Capture"].push(it);
      } else {
        grouped["FFmpeg Processing"].push(it);
      }
      continue;
    }

    let placed = false;
    for (const [gname, keys] of Object.entries(subgroupDefinitions)) {
      if (keys.includes(it.key)) {
        grouped[gname].push(it);
        placed = true;
        break;
      }
    }
    if (!placed) ungrouped.push(it);
  }

  if (isScreenshotCaptureProcessingSection) {
    const ffmpegFieldOrder = [
      "ffmpeg_limit",
      "process_limit",
      "ffmpeg_compression",
    ];
    grouped["FFmpeg Processing"].sort((left, right) => {
      const leftIndex = ffmpegFieldOrder.indexOf(left.key);
      const rightIndex = ffmpegFieldOrder.indexOf(right.key);
      return (
        (leftIndex === -1 ? ffmpegFieldOrder.length : leftIndex) -
        (rightIndex === -1 ? ffmpegFieldOrder.length : rightIndex)
      );
    });
  }

  return (
    <div className="space-y-6">
      {pathParts[0] === "DEFAULT" &&
        regularItems.some((item) => item.key === "upload_order") && (
          <p className="ua-config-service-description text-xs leading-relaxed">
            For upload workflows and qBittorrent requirements, see the{" "}
            <a
              href="https://github.com/wastaken7/Upload-Assistant/blob/development/docs/upload-order-and-bandwidth-control.md"
              target="_blank"
              rel="noopener noreferrer"
              className="ua-config-service-action inline-flex items-center gap-1 font-semibold hover:underline"
            >
              upload order and bandwidth control guide
              <LucideIcon name="external-link" className="h-3 w-3" />
            </a>
            .
          </p>
        )}
      {isTorrentClientsRoot && (
        <React.Fragment>
          <window.UARouting routing={routing} saving={isSaving} />
          {clientSelectionItem && (
            <section className="ua-config-section relative overflow-visible rounded-xl border">
              <div className="ua-config-section-heading border-b px-4 py-3">
                <h2 className="text-sm font-semibold">Client Selection</h2>
                <p className="ua-config-service-description mt-1 text-xs">
                  Choose the default client and optional clients used for
                  injection and torrent searches.
                </p>
              </div>
              <div className="ua-config-section-panel grid grid-cols-1 gap-4 p-4 lg:grid-cols-3">
                {(clientSelectionItem.children || []).map((item) => (
                  <ConfigLeaf
                    key={`DEFAULT/${item.key}`}
                    item={item}
                    pathParts={["DEFAULT"]}
                    depth={0}
                    isDarkMode={isDarkMode}
                    fullWidth={true}
                    allImageHosts={allImageHosts}
                    usedImageHosts={usedImageHosts}
                    torrentClients={torrentClients}
                    externalToolStatus={externalToolStatuses?.[item.key]}
                    onValueChange={onValueChange}
                  />
                ))}
              </div>
            </section>
          )}
          <TorrentClientCreator
            templateItems={subsections}
            configuredNames={
              new Set(
                userTorrentClientItems.map((item) =>
                  String(item.key).toLowerCase(),
                ),
              )
            }
            onAddClient={onAddTorrentClient}
          />
          <div className="flex items-end justify-between gap-4">
            <div>
              <h2 className="text-base font-semibold">Configured Clients</h2>
              <p className="ua-config-page-subtitle mt-1 text-sm">
                Open a client to edit its connection, paths and injection
                settings.
              </p>
            </div>
            <span className="ua-config-service-description shrink-0 text-sm">
              {configuredTorrentClientItems.length}{" "}
              {configuredTorrentClientItems.length === 1 ? "client" : "clients"}
            </span>
          </div>
          {configuredTorrentClientItems.length === 0 && (
            <div className="ua-config-state-panel rounded-xl border p-5 text-sm">
              No torrent clients are configured yet. Use Add Torrent Client to
              create one.
            </div>
          )}
        </React.Fragment>
      )}
      {/* Regular form fields, optionally grouped into subheaders */}
      {(ungrouped.length > 0 ||
        Object.values(grouped).some((g) => g.length > 0)) && (
        <div className="space-y-4">
          {/* Ungrouped items */}
          {ungrouped.length > 0 && (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
              {ungrouped.map((item) => {
                const leafPath = [...pathParts, item.key].join("/");
                return (
                  <ConfigLeaf
                    key={leafPath}
                    item={item}
                    pathParts={pathParts}
                    depth={depth}
                    isDarkMode={isDarkMode}
                    fullWidth={fullWidth}
                    allImageHosts={allImageHosts}
                    usedImageHosts={usedImageHosts}
                    torrentClients={torrentClients}
                    externalToolStatus={externalToolStatuses?.[item.key]}
                    onValueChange={onValueChange}
                  />
                );
              })}
            </div>
          )}

          {/* Grouped subheaders */}
          {Object.keys(grouped).map((gname) => {
            const itemsInGroup = grouped[gname] || [];
            if (!itemsInGroup.length) return null;
            if (
              gname === "Screenshot Overlays" &&
              isScreenshotEnhancementsSection
            ) {
              return (
                <ScreenshotOverlaySettings
                  key={gname}
                  items={itemsInGroup}
                  pathParts={pathParts}
                  pendingChanges={pendingChanges}
                  isDarkMode={isDarkMode}
                  onValueChange={onValueChange}
                />
              );
            }
            if (gname === "Sonarr" || gname === "Radarr") {
              return (
                <ArrIntegrationSettings
                  key={gname}
                  service={gname}
                  items={itemsInGroup}
                  pathParts={pathParts}
                  pendingChanges={pendingChanges}
                  isDarkMode={isDarkMode}
                  allImageHosts={allImageHosts}
                  usedImageHosts={usedImageHosts}
                  torrentClients={torrentClients}
                  onValueChange={onValueChange}
                />
              );
            }
            if (
              isImageHostingSection ||
              isScreenshotCaptureProcessingSection ||
              isScreenshotEnhancementsSection
            ) {
              const subgroupParentKey = isImageHostingSection
                ? "IMAGE HOSTING"
                : isScreenshotCaptureProcessingSection
                  ? "SCREENSHOT CAPTURE AND PROCESSING"
                  : "SCREENSHOT ENHANCEMENTS";
              const subgroupKey = [...pathParts, subgroupParentKey, gname].join(
                "/",
              );
              return (
                <section
                  key={subgroupKey}
                  className="ua-config-section overflow-hidden rounded-xl border"
                >
                  <div className="ua-config-section-heading border-b px-4 py-3">
                    <h3 className="text-sm font-semibold">{gname}</h3>
                    {isImageHostingSection && gname === "Image Hosts" && (
                      <p className="ua-config-service-description mt-1 text-xs">
                        Choose image hosts in priority order. Each provider can
                        only be selected once; leave unused slots blank.
                      </p>
                    )}
                  </div>
                  <div className="ua-config-section-panel p-4">
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
                      {itemsInGroup.map((item) => {
                        const leafPath = [...pathParts, item.key].join("/");
                        return (
                          <ConfigLeaf
                            key={leafPath}
                            item={item}
                            pathParts={pathParts}
                            depth={depth}
                            isDarkMode={isDarkMode}
                            fullWidth={fullWidth}
                            allImageHosts={allImageHosts}
                            usedImageHosts={usedImageHosts}
                            torrentClients={torrentClients}
                            externalToolStatus={
                              externalToolStatuses?.[item.key]
                            }
                            onValueChange={onValueChange}
                          />
                        );
                      })}
                    </div>
                  </div>
                </section>
              );
            }
            const headerClass = isDarkMode
              ? "text-sm font-semibold text-gray-200 border-b pb-1 mb-3"
              : "text-sm font-semibold text-gray-700 border-b pb-1 mb-3";
            return (
              <div key={gname}>
                <div className={headerClass}>{gname}</div>
                <div className="mb-4 grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
                  {itemsInGroup.map((item) => {
                    const leafPath = [...pathParts, item.key].join("/");
                    return (
                      <ConfigLeaf
                        key={leafPath}
                        item={item}
                        pathParts={pathParts}
                        depth={depth}
                        isDarkMode={isDarkMode}
                        fullWidth={fullWidth}
                        allImageHosts={allImageHosts}
                        usedImageHosts={usedImageHosts}
                        torrentClients={torrentClients}
                        externalToolStatus={externalToolStatuses?.[item.key]}
                        onValueChange={onValueChange}
                      />
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Subsections */}
      {subsections.map((item) => {
        const isTorrentClientConfig =
          pathParts.includes("TORRENT_CLIENTS") && depth === 0;
        if (
          isTorrentClientConfig &&
          !configuredTorrentClientNames.has(String(item.key).toLowerCase())
        ) {
          return null;
        }
        const isMetadataCachingSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "METADATA CACHING";
        const isArrIntegrationSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "ARR INTEGRATION";
        const isExternalToolsSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "EXTERNAL TOOL PATHS";
        const isProwlarrSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "PROWLARR CREDENTIAL FALLBACK";
        const isImageHostingSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "IMAGE HOSTING";
        const isScreenshotCaptureProcessingSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) ===
            "SCREENSHOT CAPTURE AND PROCESSING";
        const isScreenshotEnhancementsSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "SCREENSHOT ENHANCEMENTS";
        const isGeneralDescriptionSettingsSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) === "GENERAL DESCRIPTION SETTINGS";
        const isDescriptionHeadersOverridesSubsection =
          pathParts[0] === "DEFAULT" &&
          depth === 0 &&
          item.subsection === true &&
          normalizeConfigHeading(item.key) ===
            "DESCRIPTION HEADERS AND OVERRIDES";
        const isStaticSubsection =
          item.subsection === true && !isMetadataCachingSubsection;
        const isCollapsible = isTorrentClientConfig;
        const nextPath = item.subsection ? pathParts : [...pathParts, item.key];
        const nextDepth = item.subsection ? depth : depth + 1;
        const groupKey = [...pathParts, item.key].join("/");
        const isOpen = expandedGroups.has(groupKey);
        const torrentClientType = isTorrentClientConfig
          ? (item.children || []).find(
              (child) => child.key === "torrent_client",
            )?.value
          : "";
        const clientTestState = isTorrentClientConfig
          ? clientTestStates?.get(String(item.key).toLowerCase())
          : null;

        if (isMetadataCachingSubsection) {
          const serviceOverrides = (item.children || []).find(
            (child) => child.key === "metadata_cache_services",
          );
          const cacheSettings = (item.children || []).filter(
            (child) => child.key !== "metadata_cache_services",
          );
          return (
            <React.Fragment key={groupKey}>
              <section className="ua-config-section overflow-hidden rounded-xl border">
                <div className="ua-config-section-heading border-b px-4 py-3">
                  <h2 className="text-sm font-semibold">Metadata Cache</h2>
                </div>
                <div className="ua-config-section-panel p-4">
                  <ItemList
                    items={cacheSettings}
                    pathParts={pathParts}
                    depth={depth}
                    isDarkMode={isDarkMode}
                    allImageHosts={allImageHosts}
                    usedImageHosts={usedImageHosts}
                    fullWidth={true}
                    expandedGroups={expandedGroups}
                    toggleGroup={toggleGroup}
                    torrentClients={torrentClients}
                    externalToolStatuses={externalToolStatuses}
                    externalToolStatusError={externalToolStatusError}
                    isCheckingExternalTools={isCheckingExternalTools}
                    onCheckExternalTools={onCheckExternalTools}
                    onValueChange={onValueChange}
                  />
                </div>
              </section>
              {serviceOverrides && (
                <MetadataCacheServices
                  item={serviceOverrides}
                  pathParts={pathParts}
                  depth={depth}
                  isDarkMode={isDarkMode}
                  allImageHosts={allImageHosts}
                  usedImageHosts={usedImageHosts}
                  expandedGroups={expandedGroups}
                  toggleGroup={toggleGroup}
                  torrentClients={torrentClients}
                  onValueChange={onValueChange}
                />
              )}
            </React.Fragment>
          );
        }

        if (isGeneralDescriptionSettingsSubsection) {
          const logoKeys = new Set(["add_logo", "logo_size", "logo_language"]);
          const logoSettings = (item.children || []).filter((child) =>
            logoKeys.has(child.key),
          );
          const generalDescriptionItems = (item.children || []).filter(
            (child) => !logoKeys.has(child.key),
          );
          const generalDescriptionSettings = [
            ...generalDescriptionItems.filter(
              (child) => child.key === "episode_overview",
            ),
            ...generalDescriptionItems.filter(
              (child) =>
                child.key !== "episode_overview" &&
                child.key !== "audible_domain",
            ),
            ...generalDescriptionItems.filter(
              (child) => child.key === "audible_domain",
            ),
          ];

          const renderDescriptionSettings = (heading, settings) => (
            <section className="ua-config-section overflow-hidden rounded-xl border">
              <div className="ua-config-section-heading border-b px-4 py-3">
                <h2 className="text-sm font-semibold">{heading}</h2>
                {heading === "General Description Settings" && (
                  <p className="ua-config-service-description mt-1 text-xs leading-relaxed">
                    Learn how these settings affect your descriptions in the{" "}
                    <a
                      href="https://github.com/wastaken7/Upload-Assistant/blob/development/docs/description-builder.md"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="ua-config-service-action inline-flex items-center gap-1 font-semibold hover:underline"
                    >
                      description builder guide
                      <LucideIcon name="external-link" className="h-3 w-3" />
                    </a>
                    .
                  </p>
                )}
              </div>
              <div className="ua-config-section-panel p-4">
                <ItemList
                  items={settings}
                  pathParts={pathParts}
                  depth={depth}
                  isDarkMode={isDarkMode}
                  allImageHosts={allImageHosts}
                  usedImageHosts={usedImageHosts}
                  fullWidth={true}
                  expandedGroups={expandedGroups}
                  toggleGroup={toggleGroup}
                  torrentClients={torrentClients}
                  externalToolStatuses={externalToolStatuses}
                  externalToolStatusError={externalToolStatusError}
                  isCheckingExternalTools={isCheckingExternalTools}
                  onCheckExternalTools={onCheckExternalTools}
                  onValueChange={onValueChange}
                />
              </div>
            </section>
          );

          return (
            <React.Fragment key={groupKey}>
              {renderDescriptionSettings(
                "General Description Settings",
                generalDescriptionSettings,
              )}
              {renderDescriptionSettings("Logo Settings", logoSettings)}
            </React.Fragment>
          );
        }

        if (isDescriptionHeadersOverridesSubsection) {
          const releaseGroupOverrides = (item.children || []).find(
            (child) => child.key === "tag_overrides",
          );
          const descriptionSettings = (item.children || []).filter(
            (child) => child.key !== "tag_overrides",
          );

          return (
            <React.Fragment key={groupKey}>
              <section className="ua-config-section overflow-hidden rounded-xl border">
                <div className="ua-config-section-heading border-b px-4 py-3">
                  <h2 className="text-sm font-semibold">
                    Description Headers and Signature
                  </h2>
                </div>
                <div className="ua-config-section-panel p-4">
                  <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4">
                    {descriptionSettings.map((field) => (
                      <ConfigLeaf
                        key={`${groupKey}/${field.key}`}
                        item={field}
                        pathParts={pathParts}
                        depth={depth}
                        isDarkMode={isDarkMode}
                        fullWidth={true}
                        allImageHosts={allImageHosts}
                        usedImageHosts={usedImageHosts}
                        torrentClients={torrentClients}
                        onValueChange={onValueChange}
                      />
                    ))}
                  </div>
                </div>
              </section>
              {releaseGroupOverrides && (
                <ReleaseGroupOverrides
                  item={releaseGroupOverrides}
                  pathParts={pathParts}
                  pendingValue={
                    pendingChanges?.get(
                      [...pathParts, releaseGroupOverrides.key].join("/"),
                    )?.value
                  }
                  onValueChange={onValueChange}
                />
              )}
            </React.Fragment>
          );
        }

        const nested = isTorrentClientConfig ? (
          <TorrentClientSettings
            items={item.children}
            pathParts={nextPath}
            isDarkMode={isDarkMode}
            allImageHosts={allImageHosts}
            usedImageHosts={usedImageHosts}
            torrentClients={torrentClients}
            onBrowseFolder={onBrowseFolder}
            onValueChange={onValueChange}
          />
        ) : (
          <ItemList
            items={item.children}
            pathParts={nextPath}
            depth={nextDepth}
            isDarkMode={isDarkMode}
            allImageHosts={allImageHosts}
            usedImageHosts={usedImageHosts}
            fullWidth={isStaticSubsection || isCollapsible}
            expandedGroups={expandedGroups}
            toggleGroup={toggleGroup}
            torrentClients={torrentClients}
            pendingChanges={pendingChanges}
            externalToolStatuses={externalToolStatuses}
            externalToolStatusError={externalToolStatusError}
            isCheckingExternalTools={isCheckingExternalTools}
            onCheckExternalTools={onCheckExternalTools}
            onValueChange={onValueChange}
          />
        );

        if (
          isArrIntegrationSubsection ||
          isImageHostingSubsection ||
          isScreenshotCaptureProcessingSubsection ||
          isScreenshotEnhancementsSubsection
        ) {
          return <React.Fragment key={groupKey}>{nested}</React.Fragment>;
        }

        if (isStaticSubsection) {
          const headingDescription = getConfigHeadingDescription(item.key);
          return (
            <section
              key={groupKey}
              className="ua-config-section overflow-hidden rounded-xl border"
            >
              <div className="ua-config-section-heading border-b px-4 py-3">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div>
                    <h2 className="text-sm font-semibold">
                      {formatConfigHeading(item.key)}
                    </h2>
                    {headingDescription && (
                      <p className="ua-config-service-description mt-1 text-xs">
                        {headingDescription}
                      </p>
                    )}
                  </div>
                  {isExternalToolsSubsection && (
                    <button
                      type="button"
                      className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-sm font-semibold"
                      disabled={isCheckingExternalTools}
                      onClick={onCheckExternalTools}
                    >
                      {isCheckingExternalTools ? "Checking…" : "Check tools"}
                    </button>
                  )}
                  {isProwlarrSubsection && (
                    <button
                      type="button"
                      className="ua-config-service-action shrink-0 rounded-lg border px-3 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
                      disabled={prowlarrTestState?.status === "loading"}
                      onClick={onTestProwlarr}
                    >
                      {prowlarrTestState?.status === "loading"
                        ? "Testing…"
                        : "Test Connection"}
                    </button>
                  )}
                </div>
                {isExternalToolsSubsection && externalToolStatusError && (
                  <div
                    className="ua-config-warning mt-3 rounded-lg border px-3 py-2 text-xs"
                    role="alert"
                  >
                    {externalToolStatusError}
                  </div>
                )}
                {isExternalToolsSubsection &&
                  Object.keys(externalToolStatuses || {}).length > 0 && (
                    <div className="ua-external-tool-status-key mt-3 flex flex-wrap gap-x-3 gap-y-1 text-xs">
                      <span className="ua-external-tool-status-key-label font-semibold">
                        Status:
                      </span>
                      <span>
                        <strong>Configured</strong> — custom path
                      </span>
                      <span>
                        <strong>Detected</strong> — found on the host system
                      </span>
                      <span>
                        <strong>Managed</strong> — UA-managed copy ready
                      </span>
                      <span>
                        <strong>Automatic</strong> — UA downloads it when
                        required
                      </span>
                    </div>
                  )}
                {isProwlarrSubsection && prowlarrTestState?.message && (
                  <div
                    className={
                      "mt-3 rounded-lg border px-3 py-2 text-xs " +
                      (prowlarrTestState.status === "success"
                        ? "border-green-500/40 text-green-500"
                        : "border-red-500/40 text-red-500")
                    }
                    role="status"
                  >
                    {prowlarrTestState.message}
                  </div>
                )}
              </div>
              <div className="ua-config-section-panel p-4">{nested}</div>
            </section>
          );
        }

        if (isCollapsible) {
          return (
            <div
              key={groupKey}
              className="ua-config-accordion overflow-hidden rounded-xl border"
              data-open={isOpen ? "true" : "false"}
            >
              <button
                type="button"
                onClick={() => toggleGroup(groupKey)}
                className="ua-config-accordion-trigger flex w-full items-center justify-between gap-3 px-4 py-3 text-left text-sm font-semibold"
                aria-expanded={isOpen}
              >
                <span>
                  {item.subsection === true ? (
                    formatConfigHeading(item.key)
                  ) : isTorrentClientConfig ? (
                    <span className="flex flex-wrap items-center gap-2">
                      <span>{getConfigBlockLabel(item.key)}</span>
                      {torrentClientType && (
                        <span className="ua-config-client-type rounded-full px-2 py-0.5 text-xs font-medium">
                          {TORRENT_CLIENT_TYPE_LABELS[
                            String(torrentClientType).toLowerCase()
                          ] || formatDisplayLabel(torrentClientType)}
                        </span>
                      )}
                      {item.source === "removing" && (
                        <span className="rounded-full bg-red-500/15 px-2 py-0.5 text-xs font-medium text-red-500">
                          Pending removal
                        </span>
                      )}
                      {item.source === "renaming" && (
                        <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-xs font-medium text-amber-500">
                          Renamed from {item.renamedFrom}
                        </span>
                      )}
                    </span>
                  ) : (
                    getTrackerDisplayName(item.key)
                  )}
                </span>
                <span
                  className="ua-config-accordion-chevron text-lg transition-transform"
                  style={{
                    transform: isOpen ? "rotate(90deg)" : "rotate(0deg)",
                  }}
                  aria-hidden="true"
                >
                  <LucideIcon
                    name="chevron-right"
                    className="h-[18px] w-[18px]"
                  />
                </span>
              </button>
              {isOpen && (
                <div className="ua-config-accordion-panel border-t p-4">
                  {item.source === "removing" ? (
                    <div className="ua-config-state-panel rounded-lg border p-4 text-sm">
                      This client will be removed when you save the
                      configuration.
                    </div>
                  ) : (
                    nested
                  )}
                  {isTorrentClientConfig &&
                    ["config", "pending", "renaming", "removing"].includes(
                      item.source,
                    ) && (
                      <div className="mt-5 space-y-3 border-t pt-4">
                        {clientTestState?.message && (
                          <div
                            className={
                              "rounded-lg border px-3 py-2 text-sm " +
                              (clientTestState.status === "success"
                                ? "border-green-500/40 text-green-500"
                                : clientTestState.status === "error"
                                  ? "border-red-500/40 text-red-500"
                                  : "ua-config-service-description")
                            }
                            role="status"
                          >
                            {clientTestState.message}
                          </div>
                        )}
                        <div className="flex flex-wrap justify-end gap-2">
                          {item.source !== "removing" && (
                            <React.Fragment>
                              <button
                                type="button"
                                className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
                                disabled={clientTestState?.status === "loading"}
                                onClick={() => onTestTorrentClient(item.key)}
                              >
                                {clientTestState?.status === "loading"
                                  ? "Testing..."
                                  : "Test Connection"}
                              </button>
                              <button
                                type="button"
                                className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold"
                                onClick={() => onRenameTorrentClient(item.key)}
                              >
                                Rename Client
                              </button>
                            </React.Fragment>
                          )}
                          <button
                            type="button"
                            className="rounded-lg border border-red-500/50 px-3 py-2 text-sm font-semibold text-red-500 hover:bg-red-500/10"
                            onClick={async () => {
                              if (item.source === "pending") {
                                onRemovePendingTorrentClient(item.key);
                                return;
                              }
                              if (item.source === "removing") {
                                onUndoRemoveTorrentClient(item.key);
                                return;
                              }
                              await onRemoveTorrentClient(item.key);
                            }}
                          >
                            {item.source === "pending"
                              ? "Discard Client"
                              : item.source === "removing"
                                ? "Undo Removal"
                                : "Remove Client"}
                          </button>
                        </div>
                      </div>
                    )}
                </div>
              )}
            </div>
          );
        }

        return <div key={groupKey}>{nested}</div>;
      })}
    </div>
  );
}

// Promise-based, theme-aware confirmation modal to avoid blocking `confirm()`.
// Returns a Promise that resolves to true (confirmed) or false (cancelled).
function showConfirmModal(opts) {
  // Accept either a string (message) or an options object { title, message, confirmLabel }
  const options = typeof opts === "string" ? { message: opts } : opts || {};
  return new Promise((resolve) => {
    const previousFocus = document.activeElement;
    const fallbackFocus = options.returnFocusSelector
      ? document.querySelector(options.returnFocusSelector)
      : null;
    const configRoot = document.querySelector(".ua-config-page");
    const modeClass = configRoot?.classList.contains("ua-mode-light")
      ? "ua-mode-light"
      : "ua-mode-dark";
    const modalHost = document.body;
    const overlay = document.createElement("div");
    overlay.className = `ua-config-page ${modeClass} ua-confirm-overlay fixed inset-0 z-50 flex items-center justify-center p-4`;

    const dlg = document.createElement("div");
    dlg.className =
      "ua-confirm-dialog w-full max-w-md overflow-hidden rounded-xl border shadow-2xl";
    dlg.setAttribute("role", "dialog");
    dlg.setAttribute("aria-modal", "true");

    const msg = document.createElement("div");
    msg.className = "ua-confirm-message px-5 py-4 text-sm";
    msg.textContent = options.message || "";
    msg.id = "ua-confirm-message";
    dlg.setAttribute("aria-describedby", msg.id);

    if (options.title) {
      const titleEl = document.createElement("div");
      titleEl.className =
        "ua-confirm-title border-b px-5 py-4 text-base font-semibold";
      titleEl.textContent = options.title;
      titleEl.id = "ua-confirm-title";
      dlg.setAttribute("aria-labelledby", titleEl.id);
      dlg.appendChild(titleEl);
    }

    const btnRow = document.createElement("div");
    btnRow.className =
      "ua-confirm-actions flex justify-end gap-2 border-t px-5 py-3";

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className =
      "ua-confirm-cancel rounded-lg border px-3 py-2 text-sm font-semibold";
    cancelBtn.textContent = "Cancel";

    const okBtn = document.createElement("button");
    okBtn.type = "button";
    okBtn.className =
      "ua-confirm-danger rounded-lg border px-3 py-2 text-sm font-semibold";
    okBtn.textContent = options.confirmLabel || "Remove";

    btnRow.appendChild(cancelBtn);
    btnRow.appendChild(okBtn);
    dlg.appendChild(msg);
    dlg.appendChild(btnRow);
    overlay.appendChild(dlg);
    modalHost.appendChild(overlay);

    // Focus management
    okBtn.focus();

    function cleanup(result) {
      try {
        modalHost.removeChild(overlay);
      } catch (e) {
        /* ignore */
      }
      try {
        window.removeEventListener("keydown", keyHandler);
      } catch (e) {
        /* ignore */
      }
      window.requestAnimationFrame(() => {
        const focusTarget = previousFocus?.isConnected
          ? previousFocus
          : fallbackFocus;
        focusTarget?.focus?.();
      });
      resolve(result);
    }

    cancelBtn.addEventListener("click", () => cleanup(false));
    okBtn.addEventListener("click", () => cleanup(true));
    overlay.addEventListener("click", (ev) => {
      if (ev.target === overlay) cleanup(false);
    });
    // Keyboard handling
    function keyHandler(ev) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        cleanup(false);
        return;
      }
      if (ev.key !== "Tab") return;

      const firstButton = cancelBtn;
      const lastButton = okBtn;
      if (ev.shiftKey && document.activeElement === firstButton) {
        ev.preventDefault();
        lastButton.focus();
      } else if (!ev.shiftKey && document.activeElement === lastButton) {
        ev.preventDefault();
        firstButton.focus();
      }
    }
    window.addEventListener("keydown", keyHandler);
  });
}

function SecurityTab({ isDarkMode }) {
  const [twofaStatus, setTwofaStatus] = useState(null);
  const [setupData, setSetupData] = useState(null);
  const [verificationCode, setVerificationCode] = useState("");
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  // API tokens
  const [tokens, setTokens] = useState([]);
  const [tokensLoading, setTokensLoading] = useState(false);
  const [tokensReadOnly, setTokensReadOnly] = useState(false);
  const [newTokenLabel, setNewTokenLabel] = useState("");
  const [createdTokenRaw, setCreatedTokenRaw] = useState(null);
  const [tokenMessage, setTokenMessage] = useState("");
  const [createdTokenCopied, setCreatedTokenCopied] = useState(false);

  useEffect(() => {
    loadTwofaStatus();
    loadTokens();
  }, []);

  const loadTwofaStatus = async () => {
    try {
      const response = await apiFetch(`${API_BASE}/2fa/status`);
      if (!response.ok) {
        console.error(`Failed to load 2FA status: HTTP ${response.status}`);
        setMessage("Unable to load the current 2FA status.");
        return;
      }
      const data = await response.json();
      if (data && typeof data.enabled === "boolean") {
        setTwofaStatus(data.enabled);
      } else {
        console.warn(
          "Unexpected 2FA status response shape, defaulting to disabled",
          data,
        );
        setMessage("Unable to read the current 2FA status.");
      }
    } catch (error) {
      console.error("Failed to load 2FA status:", error);
      setMessage("Unable to load the current 2FA status.");
    }
  };

  const handleSetup2FA = async () => {
    setLoading(true);
    setMessage("");
    try {
      const response = await apiFetch(`${API_BASE}/2fa/setup`, {
        method: "POST",
      });
      const data = await response.json();
      if (data.success) {
        setSetupData(data);
        setRecoveryCodes(data.recovery_codes || null);
        setMessage(
          "Scan the QR code with your authenticator app, then enter the 6-digit code below.",
        );
      } else {
        setMessage(data.error || "Failed to setup 2FA");
      }
    } catch (error) {
      setMessage("Failed to setup 2FA");
    }
    setLoading(false);
  };

  const handleVerifyAndEnable = async () => {
    if (!verificationCode || verificationCode.length !== 6) {
      setMessage("Please enter a valid 6-digit code");
      return;
    }

    setLoading(true);
    setMessage("");
    try {
      const response = await apiFetch(`${API_BASE}/2fa/enable`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: verificationCode }),
      });
      const data = await response.json();
      if (data.success) {
        setTwofaStatus(true);
        setSetupData(null);
        setVerificationCode("");
        setRecoveryCodes(data.recovery_codes || null);
        setMessage("2FA has been enabled successfully!");
      } else {
        setMessage(data.error || "Failed to enable 2FA");
      }
    } catch (error) {
      setMessage("Failed to enable 2FA");
    }
    setLoading(false);
  };

  const handleDisable2FA = async () => {
    const confirmed = await showConfirmModal({
      title: "Disable Two-Factor Authentication",
      message:
        "Are you sure you want to disable 2FA? This will make your account less secure.",
      confirmLabel: "Disable",
    });
    if (!confirmed) return;

    setLoading(true);
    setMessage("");
    try {
      const response = await apiFetch(`${API_BASE}/2fa/disable`, {
        method: "POST",
      });
      const data = await response.json();
      if (data.success) {
        setTwofaStatus(false);
        setMessage("2FA has been disabled.");
      } else {
        setMessage(data.error || "Failed to disable 2FA");
      }
    } catch (error) {
      setMessage("Failed to disable 2FA");
    }
    setLoading(false);
  };

  const loadTokens = async () => {
    setTokensLoading(true);
    setTokenMessage("");
    try {
      const resp = await apiFetch(`${API_BASE}/tokens`);
      const data = await resp.json();
      if (data && data.success) {
        setTokens(data.tokens || []);
        setTokensReadOnly(Boolean(data.read_only));
      } else {
        setTokenMessage(data.error || "Failed to load tokens");
      }
    } catch (err) {
      setTokenMessage("Failed to load tokens");
    }
    setTokensLoading(false);
  };

  const handleCreateToken = async () => {
    setTokenMessage("");
    setCreatedTokenRaw(null);
    try {
      const resp = await apiFetch(`${API_BASE}/tokens`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "generate",
          label: newTokenLabel || "",
          persist: false,
        }),
      });
      const data = await resp.json();
      if (data && data.success && data.token) {
        setCreatedTokenRaw(data.token);
        if (!data.persisted) {
          setTokenMessage(
            'Generated token (not yet stored). Click "Store" to persist, or copy it now.',
          );
        } else {
          setTokenMessage("Token created and persisted.");
        }
      } else {
        setTokenMessage(data.error || "Failed to create token");
      }
    } catch (err) {
      setTokenMessage("Failed to create token");
    }
  };

  const handleStoreToken = async (token) => {
    if (!token) return;
    setTokenMessage("");
    try {
      const resp = await apiFetch(`${API_BASE}/tokens`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "store",
          token,
          label: newTokenLabel || "",
        }),
      });
      const data = await resp.json();
      if (data && data.success) {
        setTokenMessage("Token stored successfully");
        setCreatedTokenRaw(null);
        setNewTokenLabel("");
        await loadTokens();
      } else {
        setTokenMessage(data.error || "Failed to store token");
      }
    } catch (err) {
      setTokenMessage("Failed to store token");
    }
  };

  const handleRevokeToken = async (id) => {
    const ok = await showConfirmModal({
      message: `Revoke token ${id.slice(0, 8)}...?`,
      confirmLabel: "Revoke",
    });
    if (!ok) return;
    setTokenMessage("");
    try {
      const resp = await apiFetch(`${API_BASE}/tokens`, {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      const data = await resp.json();
      if (data && data.success) {
        await loadTokens();
      } else {
        setTokenMessage(data.error || "Failed to revoke token");
      }
    } catch (err) {
      setTokenMessage("Failed to revoke token");
    }
  };

  // QR code data URL for setup (generated client-side to avoid leaking the TOTP secret
  // to third-party QR services). We lazily load a small QR library and generate a
  // data URL from the provided `setupData.uri`.
  const [qrDataUrl, setQrDataUrl] = useState(null);
  const [recoveryCodes, setRecoveryCodes] = useState(null);

  useEffect(() => {
    let cancelled = false;
    async function gen() {
      if (!setupData || !setupData.uri) {
        setQrDataUrl(null);
        return;
      }
      try {
        const lib = await loadQRCodeLib();
        // The UMD exposes either `qrcode` or `QRCode`; both provide `toDataURL`
        const toDataURL =
          (lib && lib.toDataURL) ||
          (lib && lib.QRCode && lib.QRCode.toDataURL) ||
          (window.qrcode && window.qrcode.toDataURL) ||
          (window.QRCode && window.QRCode.toDataURL);
        if (!toDataURL) {
          setQrDataUrl(null);
          return;
        }
        const dataUrl = await toDataURL(setupData.uri, {
          width: 200,
          margin: 1,
        });
        if (!cancelled) setQrDataUrl(dataUrl);
      } catch (err) {
        // Fail silently; optional fallback could request a backend-provided image
        setQrDataUrl(null);
      }
    }
    gen();
    return () => {
      cancelled = true;
    };
  }, [setupData?.uri]);

  const twofaMessageStatus = /failed|invalid|unable|error/i.test(message)
    ? "error"
    : /success|enabled|disabled/i.test(message)
      ? "success"
      : "info";
  const tokenMessageStatus = /failed|unavailable|no token|read-only/i.test(
    tokenMessage,
  )
    ? "error"
    : "success";

  return (
    <div
      className="ua-config-section overflow-hidden rounded-xl border"
      data-color-mode={isDarkMode ? "dark" : "light"}
    >
      <h2 className="ua-config-section-heading border-b px-4 py-3 text-base font-semibold sm:px-5 sm:py-4">
        Two-Factor Authentication (2FA)
      </h2>

      <div className="ua-config-section-panel space-y-4 p-4 sm:p-5">
        <div className="ua-config-state-panel rounded-xl border p-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h3
                className={`font-medium ${isDarkMode ? "text-white" : "text-gray-900"}`}
              >
                2FA Status:{" "}
                {twofaStatus === null
                  ? "Loading..."
                  : twofaStatus
                    ? "Enabled"
                    : "Disabled"}
              </h3>
              <p
                className={`text-sm mt-1 ${isDarkMode ? "text-gray-300" : "text-gray-600"}`}
              >
                {twofaStatus
                  ? "Your account is protected with time-based one-time passwords."
                  : "Enable 2FA to add an extra layer of security to your account."}
              </p>
            </div>
            <div className="flex flex-shrink-0 gap-2">
              {twofaStatus === false && (
                <button
                  type="button"
                  onClick={handleSetup2FA}
                  disabled={loading}
                  className="ua-config-save-button w-full rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
                >
                  {loading ? "Setting up..." : "Enable 2FA"}
                </button>
              )}
              {twofaStatus && (
                <button
                  type="button"
                  onClick={handleDisable2FA}
                  disabled={loading}
                  className="ua-config-danger-button w-full rounded-lg border px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
                >
                  {loading ? "Disabling..." : "Disable 2FA"}
                </button>
              )}
            </div>
          </div>
        </div>

        {setupData && (
          <div className="ua-config-admin-setup rounded-xl border p-4">
            <h4
              className={`font-medium mb-2 ${isDarkMode ? "text-white" : "text-gray-900"}`}
            >
              Setup 2FA
            </h4>
            <p
              className={`text-sm mb-4 ${isDarkMode ? "text-gray-300" : "text-gray-600"}`}
            >
              Scan this QR code with your authenticator app (Google
              Authenticator, Authy, etc.):
            </p>
            <div className="mb-4 overflow-hidden">
              {qrDataUrl
                ? React.createElement("img", {
                    src: qrDataUrl,
                    alt: "2FA QR Code",
                    className:
                      "mx-auto h-auto max-w-full rounded-lg border bg-white p-2",
                  })
                : React.createElement(
                    "div",
                    {
                      className:
                        "mx-auto border rounded w-48 h-48 flex items-center justify-center text-sm text-gray-500",
                      role: "status",
                    },
                    "QR unavailable — please copy the secret manually",
                  )}
            </div>
            <p
              className={`text-xs mb-4 text-center ${isDarkMode ? "text-gray-400" : "text-gray-500"}`}
            >
              Or manually enter:{" "}
              <code
                className={`px-2 py-1 rounded ${isDarkMode ? "bg-gray-600" : "bg-gray-200"}`}
              >
                {setupData.secret}
              </code>
            </p>
            <p
              className={`text-xs mb-4 ${isDarkMode ? "text-gray-400" : "text-gray-500"}`}
            >
              <strong>To store in environment variable:</strong> Set{" "}
              <code className="ua-config-admin-code break-all rounded px-1 py-0.5 text-xs">
                UA_WEBUI_TOTP_SECRET={setupData.secret}
              </code>
              <br />
              <strong>To copy to a password manager:</strong> Save the secret
              shown above in its TOTP field.
            </p>
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={verificationCode}
                onChange={(e) =>
                  setVerificationCode(
                    e.target.value.replace(/\D/g, "").slice(0, 6),
                  )
                }
                placeholder="000000"
                className="ua-config-input min-w-0 flex-1 rounded-lg border px-3 py-2"
                maxLength="6"
                inputMode="numeric"
                autoComplete="one-time-code"
                aria-label="Six-digit verification code"
              />
              <button
                type="button"
                onClick={handleVerifyAndEnable}
                disabled={loading || verificationCode.length !== 6}
                className="ua-config-save-button rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50"
              >
                Verify & Enable
              </button>
            </div>
            {recoveryCodes && (
              <div
                className={`mt-4 p-3 rounded text-sm ${isDarkMode ? "bg-gray-800 border-gray-700 text-white" : "bg-white border-gray-200 text-gray-900"}`}
              >
                <div className="font-medium mb-2">
                  One-time recovery codes (store these safely)
                </div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {recoveryCodes.map((c, idx) =>
                    React.createElement(
                      "div",
                      {
                        key: idx,
                        className: `${isDarkMode ? "px-2 py-1 bg-gray-700 text-white rounded text-xs" : "px-2 py-1 bg-gray-100 text-gray-800 rounded text-xs"}`,
                      },
                      c,
                    ),
                  )}
                </div>
              </div>
            )}
          </div>
        )}

        {message && (
          <div
            className="ua-config-admin-message rounded-lg border p-3 text-sm"
            data-status={twofaMessageStatus}
            role={twofaMessageStatus === "error" ? "alert" : "status"}
            aria-live="polite"
          >
            {message}
          </div>
        )}

        {/* API Tokens management */}
        <div className="ua-config-admin-divider mt-6 border-t pt-5">
          <h2
            className={`text-lg font-semibold mb-3 ${isDarkMode ? "text-white" : "text-gray-900"}`}
          >
            API Access Tokens
          </h2>
          <p
            className={`text-sm mb-3 ${isDarkMode ? "text-gray-300" : "text-gray-600"}`}
          >
            Create opaque bearer tokens for automation and API clients. Tokens
            are shown once when created — store them securely.
          </p>

          {createdTokenRaw && (
            <div className="ua-config-admin-setup mb-3 rounded-xl border p-3">
              <div className="font-medium mb-2">New token (store this now)</div>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <input
                  readOnly
                  value={createdTokenRaw}
                  className={
                    isDarkMode
                      ? "ua-config-input min-w-0 flex-1 rounded-lg border px-3 py-2 font-mono text-sm"
                      : "ua-config-input min-w-0 flex-1 rounded-lg border px-3 py-2 font-mono text-sm"
                  }
                />
                <button
                  onClick={async () => {
                    try {
                      if (navigator.clipboard && createdTokenRaw) {
                        await navigator.clipboard.writeText(createdTokenRaw);
                        setCreatedTokenCopied(true);
                        setTokenMessage("Token copied to clipboard");
                        setTimeout(() => setCreatedTokenCopied(false), 2000);
                      } else {
                        setTokenMessage("Clipboard unavailable");
                      }
                    } catch (err) {
                      setTokenMessage("Failed to copy token");
                    }
                  }}
                  type="button"
                  className="ua-config-service-action rounded-lg border px-3 py-2 text-sm font-semibold"
                >
                  {createdTokenCopied ? "Copied!" : "Copy"}
                </button>
                <button
                  type="button"
                  onClick={() => handleStoreToken(createdTokenRaw)}
                  className="ua-config-save-button rounded-lg px-3 py-2 text-sm font-semibold"
                >
                  Store
                </button>
              </div>
            </div>
          )}
          <div className="ua-config-state-panel mb-3 rounded-xl border p-4">
            <label
              htmlFor="new-api-token-label"
              className="mb-2 block font-medium"
            >
              Token label
            </label>
            <input
              id="new-api-token-label"
              value={newTokenLabel}
              onChange={(e) => setNewTokenLabel(e.target.value)}
              placeholder="Optional label"
              className="ua-config-input w-full rounded-lg border px-3 py-2"
            />

            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                onClick={handleCreateToken}
                className="ua-config-save-button rounded-lg px-3 py-2 text-sm font-semibold"
              >
                Generate
              </button>
            </div>
          </div>

          <div className="ua-config-state-panel rounded-xl border p-4">
            {tokenMessage && (
              <div
                className="ua-config-admin-message rounded-lg border px-3 py-2 text-sm"
                data-status={tokenMessageStatus}
                role={tokenMessageStatus === "error" ? "alert" : "status"}
                aria-live="polite"
              >
                {tokenMessage}
              </div>
            )}
            <div className="mt-4">
              <div className="flex items-center justify-between">
                <div className="text-sm font-medium mb-2">Existing tokens</div>
                {tokensReadOnly && (
                  <div className="text-xs text-yellow-400">
                    Read-only token store (env)
                  </div>
                )}
              </div>
              {tokensLoading ? (
                <div className="text-sm">Loading...</div>
              ) : tokens.length === 0 ? (
                <div className="text-sm text-gray-500">No tokens</div>
              ) : (
                <div className="space-y-2">
                  {tokens.map((t) => (
                    <div
                      key={t.id}
                      className={`flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 p-2 rounded ${isDarkMode ? "bg-gray-700" : "bg-gray-50"}`}
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <div className="text-xs font-mono flex-shrink-0">
                          {t.id.slice(0, 8)}..
                        </div>
                        <div className="text-sm truncate">
                          {t.label || "(no label)"} — {t.user}
                        </div>
                      </div>
                      <div className="flex items-center gap-2 flex-shrink-0">
                        <div className="text-sm text-gray-500">
                          {t.expiry
                            ? new Date(t.expiry * 1000).toLocaleString()
                            : "no expiry"}
                        </div>
                        <button
                          type="button"
                          onClick={() => handleRevokeToken(t.id)}
                          className="ua-config-danger-button rounded-lg border px-2.5 py-1.5 text-sm font-semibold"
                        >
                          Revoke
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function AccessLogTab({ isDarkMode }) {
  const [level, setLevel] = useState("access_denied");
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  const [logEntries, setLogEntries] = useState([]);
  const [logLoading, setLogLoading] = useState(false);
  const [whitelist, setWhitelist] = useState([]);
  const [blacklist, setBlacklist] = useState([]);
  const [ipLoading, setIpLoading] = useState(false);
  const [ipMessage, setIpMessage] = useState("");
  const [whitelistInput, setWhitelistInput] = useState("");
  const [blacklistInput, setBlacklistInput] = useState("");
  const [logMessage, setLogMessage] = useState("");

  useEffect(() => {
    loadLevel();
    loadLogEntries();
    loadIpSettings();
  }, []);

  const loadLevel = async () => {
    try {
      const response = await apiFetch(`${API_BASE}/access_log/level`);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data && data.success) {
        setLevel(data.level || "access_denied");
      } else {
        setMessage(data.error || "Failed to load level");
      }
    } catch (error) {
      setMessage("Failed to load current level");
    }
  };

  const loadLogEntries = async () => {
    setLogLoading(true);
    setLogMessage("");
    try {
      const response = await apiFetch(`${API_BASE}/access_log/entries?n=50`);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data && data.success) {
        setLogEntries(data.entries || []);
      } else {
        console.warn("Failed to load log entries:", data.error);
        setLogMessage(data.error || "Failed to load log entries");
      }
    } catch (error) {
      console.warn("Failed to load log entries:", error);
      setLogMessage("Failed to load log entries");
    }
    setLogLoading(false);
  };

  const handleSave = async () => {
    setLoading(true);
    setMessage("");
    try {
      const response = await apiFetch(`${API_BASE}/access_log/level`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ level }),
      });
      const data = await response.json();
      if (data && data.success) {
        setMessage("Saved.");
        // Refresh log entries to show the change
        loadLogEntries();
      } else {
        setMessage(data.error || "Save failed");
      }
    } catch (error) {
      setMessage("Save failed");
    }
    setLoading(false);
  };

  const loadIpSettings = async () => {
    try {
      const response = await apiFetch(`${API_BASE}/ip_control`);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data && data.success) {
        setWhitelist(data.whitelist || []);
        setBlacklist(data.blacklist || []);
      } else {
        console.warn("Failed to load IP settings:", data.error);
        setIpMessage(data.error || "Failed to load IP settings");
      }
    } catch (error) {
      console.warn("Failed to load IP settings:", error);
      setIpMessage("Failed to load IP settings");
    }
  };

  const handleIpSave = async () => {
    setIpLoading(true);
    setIpMessage("");
    try {
      const response = await apiFetch(`${API_BASE}/ip_control`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ whitelist, blacklist }),
      });
      const data = await response.json();
      if (data && data.success) {
        setIpMessage("Saved.");
      } else {
        setIpMessage(data.error || "Save failed");
      }
    } catch (error) {
      setIpMessage("Save failed");
    }
    setIpLoading(false);
  };

  const addToWhitelist = (ip) => {
    if (ip && !whitelist.includes(ip)) {
      setWhitelist([...whitelist, ip]);
    }
  };

  const removeFromWhitelist = (ip) => {
    setWhitelist(whitelist.filter((item) => item !== ip));
  };

  const addToBlacklist = (ip) => {
    if (ip && !blacklist.includes(ip)) {
      setBlacklist([...blacklist, ip]);
    }
  };

  const removeFromBlacklist = (ip) => {
    setBlacklist(blacklist.filter((item) => item !== ip));
  };

  const commitWhitelistInput = () => {
    const ip = whitelistInput.trim();
    if (!ip) return;
    addToWhitelist(ip);
    setWhitelistInput("");
  };

  const commitBlacklistInput = () => {
    const ip = blacklistInput.trim();
    if (!ip) return;
    addToBlacklist(ip);
    setBlacklistInput("");
  };

  return (
    <div className="space-y-5" data-color-mode={isDarkMode ? "dark" : "light"}>
      {/* IP Control Panel */}
      <section className="ua-config-section overflow-hidden rounded-xl border">
        <div className="ua-config-section-heading border-b px-4 py-3 sm:px-5 sm:py-4">
          <h2 className="text-base font-semibold">IP Access Control</h2>
          <p className="ua-config-service-description mt-1 text-sm">
            Control which IP addresses can access the Web UI. When a whitelist
            is present, only those addresses are allowed. Otherwise, addresses
            on the blacklist are denied.
          </p>
        </div>
        <div className="ua-config-section-panel p-4 sm:p-5">
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
            <div className="ua-config-state-panel rounded-xl border p-4">
              <label
                className={`block text-sm font-medium mb-2 ${isDarkMode ? "text-gray-200" : "text-gray-700"}`}
              >
                Whitelist (allowed IPs)
              </label>
              <div className="mb-2 flex flex-col gap-2 sm:flex-row">
                <input
                  type="text"
                  placeholder="192.168.1.100"
                  value={whitelistInput}
                  onChange={(event) => setWhitelistInput(event.target.value)}
                  className="ua-config-input min-w-0 flex-1 rounded-lg border px-3 py-2 text-sm"
                  aria-label="IP address to add to the whitelist"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      commitWhitelistInput();
                    }
                  }}
                />
                <button
                  type="button"
                  onClick={commitWhitelistInput}
                  className="ua-config-save-button rounded-lg px-3 py-2 text-sm font-semibold"
                >
                  Add
                </button>
              </div>
              <div className="flex flex-wrap gap-2">
                {whitelist.map((ip) => (
                  <span
                    key={ip}
                    className={`inline-flex items-center px-2 py-1 rounded text-xs ${isDarkMode ? "bg-green-800 text-green-200" : "bg-green-100 text-green-800"}`}
                  >
                    {ip}
                    <button
                      type="button"
                      onClick={() => removeFromWhitelist(ip)}
                      className="ml-1 inline-flex h-5 w-5 items-center justify-center rounded text-red-500 hover:text-red-700"
                      aria-label={`Remove ${ip} from the whitelist`}
                    >
                      <LucideIcon name="x" className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            </div>

            <div className="ua-config-state-panel rounded-xl border p-4">
              <label
                className={`block text-sm font-medium mb-2 ${isDarkMode ? "text-gray-200" : "text-gray-700"}`}
              >
                Blacklist (denied IPs)
              </label>
              <div className="mb-2 flex flex-col gap-2 sm:flex-row">
                <input
                  type="text"
                  placeholder="192.168.1.100"
                  value={blacklistInput}
                  onChange={(event) => setBlacklistInput(event.target.value)}
                  className="ua-config-input min-w-0 flex-1 rounded-lg border px-3 py-2 text-sm"
                  aria-label="IP address to add to the blacklist"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      commitBlacklistInput();
                    }
                  }}
                />
                <button
                  type="button"
                  onClick={commitBlacklistInput}
                  className="ua-config-danger-button rounded-lg border px-3 py-2 text-sm font-semibold"
                >
                  Add
                </button>
              </div>
              <div className="flex flex-wrap gap-2">
                {blacklist.map((ip) => (
                  <span
                    key={ip}
                    className={`inline-flex items-center px-2 py-1 rounded text-xs ${isDarkMode ? "bg-red-800 text-red-200" : "bg-red-100 text-red-800"}`}
                  >
                    {ip}
                    <button
                      type="button"
                      onClick={() => removeFromBlacklist(ip)}
                      className="ml-1 inline-flex h-5 w-5 items-center justify-center rounded text-red-500 hover:text-red-700"
                      aria-label={`Remove ${ip} from the blacklist`}
                    >
                      <LucideIcon name="x" className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            </div>
          </div>

          <div className="mt-5 flex gap-2">
            <button
              type="button"
              onClick={handleIpSave}
              disabled={ipLoading}
              className="ua-config-save-button w-full rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
            >
              {ipLoading ? "Saving..." : "Save IP Settings"}
            </button>
          </div>

          {ipMessage && (
            <div
              className="ua-config-admin-message mt-4 rounded-lg border px-3 py-2 text-sm"
              data-status={ipMessage === "Saved." ? "success" : "error"}
              role={ipMessage === "Saved." ? "status" : "alert"}
              aria-live="polite"
            >
              {ipMessage}
            </div>
          )}
        </div>
      </section>

      {/* Access Log Settings */}
      <section className="ua-config-section overflow-hidden rounded-xl border">
        <div className="ua-config-section-heading border-b px-4 py-3 sm:px-5 sm:py-4">
          <h2 className="text-base font-semibold">Access Log Settings</h2>
          <p className="ua-config-service-description mt-1 text-sm">
            Choose whether to record denied requests, every API request, or no
            access activity.
          </p>
        </div>
        <div className="ua-config-section-panel p-4 sm:p-5">
          <div className="mb-4 max-w-2xl">
            <label
              className="mb-1 block text-sm font-medium"
              htmlFor="access-log-level"
            >
              Level
            </label>
            <select
              id="access-log-level"
              value={level}
              onChange={(e) => setLevel(e.target.value)}
              className="ua-config-select mt-1 block w-full rounded-lg border px-3 py-2 text-sm"
            >
              <option value="access_denied">
                access_denied (failed attempts only)
              </option>
              <option value="access">access (log all API accesses)</option>
              <option value="disabled">disabled (no logging)</option>
            </select>
          </div>

          <div className="flex gap-2">
            <button
              type="button"
              onClick={handleSave}
              disabled={loading}
              className="ua-config-save-button w-full rounded-lg px-4 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
            >
              {loading ? "Saving..." : "Save Log Settings"}
            </button>
          </div>

          {message && (
            <div
              className="ua-config-admin-message mt-4 rounded-lg border px-3 py-2 text-sm"
              data-status={message === "Saved." ? "success" : "error"}
              role={message === "Saved." ? "status" : "alert"}
              aria-live="polite"
            >
              {message}
            </div>
          )}
        </div>
      </section>

      {/* Access Log Display */}
      <section className="ua-config-section overflow-hidden rounded-xl border">
        <div className="ua-config-section-heading flex flex-col gap-3 border-b px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-5 sm:py-4">
          <h3 className="text-base font-semibold">Recent Access Log</h3>
          <button
            type="button"
            onClick={loadLogEntries}
            disabled={logLoading}
            className="ua-config-service-action w-full rounded-lg border px-3 py-2 text-sm font-semibold disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
          >
            {logLoading ? "Loading..." : "Refresh"}
          </button>
        </div>
        <div className="ua-config-section-panel p-4 sm:p-5">
          {logMessage && (
            <div
              className="ua-config-admin-message mb-3 rounded-lg border px-3 py-2 text-sm"
              data-status="error"
              role="alert"
            >
              {logMessage}
            </div>
          )}
          {logLoading ? (
            <div
              className={`text-sm ${isDarkMode ? "text-gray-300" : "text-gray-600"}`}
            >
              Loading log entries...
            </div>
          ) : logEntries.length === 0 ? (
            <div
              className={`text-sm ${isDarkMode ? "text-gray-300" : "text-gray-600"}`}
            >
              No log entries found.
            </div>
          ) : (
            <div className="max-h-96 space-y-2 overflow-y-auto pr-1">
              {logEntries.map((entry, index) => (
                <div
                  key={index}
                  className={`p-2 rounded text-xs ${isDarkMode ? "bg-gray-700 text-gray-200" : "bg-gray-50 text-gray-800"}`}
                >
                  <div className="flex flex-col sm:flex-row sm:justify-between sm:items-start gap-1">
                    <div className="min-w-0 flex-1 break-words">
                      <span
                        className={`font-medium ${entry.success ? "text-green-600" : "text-red-600"}`}
                      >
                        {entry.method} {entry.endpoint}
                      </span>
                      <span className="ml-0 block text-gray-500 sm:ml-2 sm:inline">
                        {entry.user || "anonymous"} @{" "}
                        {entry.remote_addr || "unknown"}
                      </span>
                    </div>
                    <div className="shrink-0 text-left sm:text-right">
                      <div className="text-gray-500">
                        {new Date(entry.timestamp).toLocaleString()}
                      </div>
                      <div
                        className={`text-xs ${entry.success ? "text-green-600" : "text-red-600"}`}
                      >
                        <span className="inline-flex items-center gap-1">
                          {entry.status}
                          <LucideIcon
                            name={entry.success ? "circle-check" : "circle-x"}
                            className="h-3 w-3"
                          />
                        </span>
                      </div>
                    </div>
                  </div>
                  {entry.details && (
                    <div className="mt-1 break-words text-xs text-gray-600">
                      {entry.details}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}

const CONFIG_PAGE_KEYWORDS = {
  "torrent-clients": [
    "qBittorrent",
    "rTorrent",
    "Deluge",
    "Transmission",
    "watch folder",
    "seedbox",
  ],
  security: ["2FA", "TOTP", "two-factor", "authenticator", "API token"],
  "access-log": ["IP", "allowlist", "whitelist", "blocklist", "blacklist"],
};

/** List every setting the page can show, without its value. */
const buildConfigSearchEntries = (sections, torrentClients, trackerCatalog) => {
  const { createEntry } = window.UAConfigSearch;
  const entries = [];
  const sectionByName = new Map(
    sections.map((section) => [section.section, section]),
  );
  const addPage = (label, breadcrumb, tab, subTab = "") =>
    entries.push(
      createEntry({
        id: `page:${tab}/${subTab}`,
        label,
        breadcrumb: [breadcrumb],
        keywords: CONFIG_PAGE_KEYWORDS[tab.replace("_", "-")],
        target: { tab, subTab, paths: [] },
      }),
    );
  const addField = (item, pathParts, breadcrumb, target, options = {}) => {
    const path = [...pathParts, item.key].join("/");
    entries.push(
      createEntry({
        id: path,
        key: item.key,
        label: formatConfigFieldLabel(item.key, pathParts),
        breadcrumb: Array.from(new Set(breadcrumb)),
        help: getConfigHelpText(item, pathParts),
        ...options,
        target: { ...target, paths: [path, ...(target.paths || [])] },
      }),
    );
  };

  const defaultSection = sectionByName.get("DEFAULT");
  const defaultGroups = getDefaultNavigationGroups(defaultSection);
  for (const group of defaultGroups) {
    addPage(group.label, "Settings", "default", group.id);
  }
  // Group before splitting the upload blocks, whose new headings have no page.
  const defaultEntries = [
    ...new Set((defaultSection?.items || []).map(getDefaultItemGroupId)),
  ].flatMap((groupId) => {
    const items = defaultSection.items.filter(
      (item) => getDefaultItemGroupId(item) === groupId,
    );
    return (
      groupId === "upload" ? prepareUploadWorkflowItems(items) : items
    ).map((entry) => ({ entry, groupId }));
  });
  for (const { entry, groupId } of defaultEntries) {
    const isClientSelection = groupId === "torrent-clients";
    const breadcrumb = [
      isClientSelection
        ? getConfigSectionLabel("TORRENT_CLIENTS")
        : defaultGroups.find((group) => group.id === groupId)?.label,
      entry.subsection === true ? formatConfigHeading(entry.key) : "",
    ].filter(Boolean);
    const target = isClientSelection
      ? { tab: "torrent_clients", subTab: "" }
      : { tab: "default", subTab: groupId };
    for (const item of entry.subsection === true ? entry.children : [entry]) {
      // Unused extra Sonarr/Radarr instances are not shown on the page.
      if (
        /^(sonarr|radarr)_(url|api_key)_\d$/.test(item.key) &&
        item.source !== "config"
      ) {
        continue;
      }
      addField(
        item,
        ["DEFAULT"],
        breadcrumb,
        target,
        item.key === "metadata_cache_services"
          ? {
              label: "Service Cache Overrides",
              keywords: Object.values(METADATA_CACHE_SERVICE_LABELS),
            }
          : {},
      );
      if (item.key !== "metadata_cache_services") continue;
      const servicesPath = `DEFAULT/${item.key}`;
      for (const service of item.children || []) {
        const serviceLabel =
          METADATA_CACHE_SERVICE_LABELS[String(service.key).toLowerCase()] ||
          formatDisplayLabel(service.key);
        for (const field of service.children || []) {
          // Every service repeats these fields, so they require its name.
          const isRepeated = ["enabled", "ttl_hours"].includes(field.key);
          addField(
            field,
            ["DEFAULT", item.key, service.key],
            [breadcrumb[0], "Service Cache Overrides", serviceLabel],
            { ...target, expand: servicesPath, paths: [servicesPath] },
            {
              keywords: [service.key],
              scope: isRepeated ? `${serviceLabel} ${service.key}` : "",
            },
          );
        }
      }
    }
  }
  for (const item of sectionByName.get("IMAGES")?.items || []) {
    addField(
      item,
      ["IMAGES"],
      ["Description Formatting", getConfigSectionLabel("IMAGES")],
      { tab: "default", subTab: "descriptions" },
    );
  }

  for (const section of sections) {
    const name = section.section;
    if (["DEFAULT", "IMAGES", "TRACKERS"].includes(name)) continue;
    const sectionLabel = getConfigSectionLabel(name);
    const tab = name.toLowerCase();
    addPage(sectionLabel, "Settings", tab);
    if (name !== "TORRENT_CLIENTS") {
      for (const entry of section.items || []) {
        const isHeading = entry.subsection === true;
        for (const item of isHeading ? entry.children : [entry]) {
          addField(
            item,
            [name],
            [
              sectionLabel,
              ...(isHeading ? [formatConfigHeading(entry.key)] : []),
            ],
            { tab, subTab: "" },
          );
        }
      }
      continue;
    }
    const configuredClients = new Set(
      torrentClients.map((client) => String(client).toLowerCase()),
    );
    for (const client of section.items || []) {
      if (
        client.source === "removing" ||
        !configuredClients.has(String(client.key).toLowerCase())
      ) {
        continue;
      }
      const clientPath = `${name}/${client.key}`;
      for (const item of client.children || []) {
        if (item.key === "torrent_client") continue;
        // Paths share one editor; link options stay hidden until linking is on.
        const fallback =
          item.key === "remote_path"
            ? [`${clientPath}/local_path`]
            : ["allow_fallback", "linked_folder"].includes(item.key)
              ? [`${clientPath}/linking`]
              : [];
        addField(
          item,
          [name, client.key],
          [sectionLabel, getConfigBlockLabel(client.key)],
          { tab, subTab: "", expand: clientPath, paths: fallback },
        );
      }
    }
  }

  const trackersSection = sectionByName.get("TRACKERS");
  if (trackersSection) {
    for (const group of TRACKER_NAVIGATION_GROUPS) {
      addPage(group.label, "Trackers", "trackers", group.id);
    }
    const trackerItems = new Map(
      trackersSection.items.map((item) => [
        String(item.key).toUpperCase(),
        item,
      ]),
    );
    // Trackers repeat the same fields, so they rank after equal matches above.
    for (const tracker of trackerCatalog.trackers || []) {
      const name = String(tracker.name).toUpperCase();
      const label = tracker.display_name || getTrackerDisplayName(name);
      const subTab = tracker.configured ? "configured" : "available";
      const trackerPath = `TRACKERS/${name}`;
      const target = {
        tab: "trackers",
        subTab,
        expand: trackerPath,
        tracker: name,
        paths: [trackerPath],
      };
      entries.push(
        createEntry({
          id: trackerPath,
          label,
          key: name,
          breadcrumb: [
            tracker.configured ? "Configured Trackers" : "Available Trackers",
          ],
          target,
        }),
      );
      if (!tracker.configured) continue;
      const item = trackerItems.get(name);
      if (item?.source === "removing") continue;
      for (const field of item?.children || []) {
        const repeatsDefault =
          field.key === "tag_overrides" ||
          trackerDefaultOverrideKeys.has(field.key);
        addField(
          field,
          ["TRACKERS", item.key],
          ["Configured Trackers", label],
          target,
          {
            // The code can differ from the name, such as MTEAM and M-Team.
            keywords: [name],
            scope: repeatsDefault ? `${label} ${name}` : "",
          },
        );
      }
    }
  }
  addPage("Security", "Administration", "security");
  addPage("Access Log", "Administration", "access-log");
  return entries;
};

/** Scroll to the first path on the page. Returns false if none is rendered. */
const revealConfigPath = (paths) => {
  for (const path of paths) {
    const marker = document.querySelector(
      `[data-config-path="${CSS.escape(path)}"]`,
    );
    // Field markers use display: contents, so highlight what they wrap.
    const element = marker?.classList.contains("contents")
      ? marker.firstElementChild
      : marker;
    if (!element) continue;
    const isTall = element.offsetHeight > window.innerHeight / 2;
    element.style.scrollMarginTop = "6rem";
    element.scrollIntoView({ block: isTall ? "start" : "center" });
    // Focusing the input itself would reveal/clear its redacted placeholder.
    if (!element.hasAttribute("tabindex")) element.tabIndex = -1;
    element.focus({ preventScroll: true });
    element.dataset.searchHighlight = "true";
    window.setTimeout(() => delete element.dataset.searchHighlight, 2500);
    return true;
  }
  return false;
};

const CONFIG_SEARCH_RESULT_LIMIT = 40;

function ConfigSearchResults({ results, onOpen }) {
  const visible = results.slice(0, CONFIG_SEARCH_RESULT_LIMIT);
  return (
    <div>
      <p
        className="ua-config-nav-heading px-3 pb-2 text-xs font-semibold"
        role="status"
      >
        {results.length === 0
          ? "No settings found. Try another word."
          : results.length > visible.length
            ? `Showing ${visible.length} of ${results.length} results`
            : `${results.length} ${results.length === 1 ? "result" : "results"}`}
      </p>
      <ul className="space-y-1">
        {visible.map((entry) => (
          <li key={entry.id}>
            <button
              type="button"
              className="ua-config-nav-button"
              onClick={() => onOpen(entry.target)}
            >
              <span className="min-w-0">
                <span className="ua-config-search-result-label block break-words">
                  {entry.label}
                </span>
                <span className="block break-words text-xs font-normal">
                  {entry.breadcrumb.join(" › ")}
                </span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ConfigSidebar({
  trackers,
  searchEntries,
  onOpenSearchResult,
  onOpenTracker,
  isMobileLayout,
  sections,
  activeTab,
  activeSubTab,
  onNavigate,
  onClose,
  colorTheme,
  onColorThemeChange,
  interfaceStyle,
  onInterfaceStyleChange,
  isDarkMode,
  onToggleMode,
  updateStatus,
  onOpenUpdate,
  onOpenHelp,
  onLogout,
}) {
  const [isAppearanceOpen, setIsAppearanceOpen] = useState(() =>
    window.matchMedia
      ? !window.matchMedia("(max-width: 767px), (max-height: 760px)").matches
      : true,
  );
  const [searchQuery, setSearchQuery] = useState("");
  const searchResults = useMemo(
    () => window.UAConfigSearch.search(searchEntries, searchQuery),
    [searchEntries, searchQuery],
  );
  const isSearching = searchQuery.trim() !== "";
  const defaultSection = sections.find(
    (section) => section.section === "DEFAULT",
  );
  const defaultGroups = getDefaultNavigationGroups(defaultSection);
  const sectionByName = new Map(
    sections.map((section) => [section.section, section]),
  );
  const torrentClientsSection = sectionByName.get("TORRENT_CLIENTS");
  const usenetSection = sectionByName.get("USENET");
  const trackersSection = sectionByName.get("TRACKERS");
  const reservedSections = new Set([
    "DEFAULT",
    "IMAGES",
    "TRACKERS",
    "TORRENT_CLIENTS",
    "USENET",
  ]);
  const remainingConfigurationSections = sections.filter(
    (section) => !reservedSections.has(section.section),
  );
  const configurationNavigationItems = [];

  for (const group of defaultGroups) {
    configurationNavigationItems.push({
      id: `default-${group.id}`,
      label: group.label,
      tab: "default",
      subTab: group.id,
      nested: true,
    });
    if (group.id === "general" && torrentClientsSection) {
      configurationNavigationItems.push({
        id: torrentClientsSection.section,
        label: getConfigSectionLabel(torrentClientsSection.section),
        tab: torrentClientsSection.section.toLowerCase(),
        nested: true,
      });
    }
    if (group.id === "upload" && usenetSection) {
      configurationNavigationItems.push({
        id: usenetSection.section,
        label: getConfigSectionLabel(usenetSection.section),
        tab: usenetSection.section.toLowerCase(),
        nested: true,
      });
    }
  }

  if (
    torrentClientsSection &&
    !configurationNavigationItems.some(
      (item) => item.id === torrentClientsSection.section,
    )
  ) {
    configurationNavigationItems.push({
      id: torrentClientsSection.section,
      label: getConfigSectionLabel(torrentClientsSection.section),
      tab: torrentClientsSection.section.toLowerCase(),
      nested: true,
    });
  }
  if (
    usenetSection &&
    !configurationNavigationItems.some(
      (item) => item.id === usenetSection.section,
    )
  ) {
    configurationNavigationItems.push({
      id: usenetSection.section,
      label: getConfigSectionLabel(usenetSection.section),
      tab: usenetSection.section.toLowerCase(),
      nested: true,
    });
  }
  for (const section of remainingConfigurationSections) {
    configurationNavigationItems.push({
      id: section.section,
      label: getConfigSectionLabel(section.section),
      tab: section.section.toLowerCase(),
      nested: true,
    });
  }

  const navButton = ({ id, label, tab, subTab = "", nested = false }) => {
    const isActive = activeTab === tab && (!subTab || activeSubTab === subTab);
    return (
      <button
        key={id}
        type="button"
        className={`ua-config-nav-button ${nested ? "ua-config-nav-button-nested" : ""}`}
        data-active={isActive ? "true" : "false"}
        aria-current={isActive ? "page" : undefined}
        onClick={() => onNavigate(tab, subTab)}
      >
        <span className="ua-config-nav-indicator" aria-hidden="true"></span>
        <span>{label}</span>
      </button>
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className={`ua-config-sidebar-brand h-20 shrink-0 items-center justify-between gap-2 border-b px-3 py-3 sm:gap-3 sm:px-5 ${isMobileLayout ? "flex" : "hidden"}`}
      >
        <div className="flex min-w-0 items-center gap-2 sm:gap-3">
          <img
            src={window.UA_LOGO_URL || "/static/img/logo.svg"}
            alt="Upload-Assistant logo"
            className="h-7 w-7 shrink-0 sm:h-8 sm:w-8"
          />
          <div className="min-w-0">
            <div className="flex min-w-0 items-baseline gap-1 text-[0.68rem] font-semibold uppercase tracking-[0.12em] opacity-60 sm:text-xs sm:tracking-widest">
              <span className="truncate">Upload Assistant</span>
              {window.UA_APP_VERSION && (
                <span className="shrink-0 normal-case tracking-normal">
                  <span aria-hidden="true">·</span> {window.UA_APP_VERSION}
                </span>
              )}
            </div>
            <div className="mt-1 truncate text-lg font-bold">Configuration</div>
          </div>
        </div>
        <button
          type="button"
          className="ua-config-icon-button"
          aria-label="Close configuration navigation"
          onClick={onClose}
        >
          <LucideIcon name="x" className="h-4 w-4" />
        </button>
      </div>

      <div
        className={`ua-config-sidebar-brand h-20 shrink-0 items-center border-b px-5 ${isMobileLayout ? "hidden" : "flex"}`}
      >
        <div className="min-w-0">
          <p className="truncate text-xs font-semibold uppercase tracking-widest opacity-60">
            Upload Assistant
          </p>
          <h2 className="mt-1 truncate text-lg font-bold">Configuration</h2>
        </div>
      </div>

      <div className={`shrink-0 px-3 pt-4 ${isMobileLayout ? "" : "hidden"}`}>
        <WorkspaceSwitcher
          activeWorkspace="config"
          isDarkMode={isDarkMode}
          stretch
        />
      </div>

      {sections.length > 0 && (
        <div className="shrink-0 px-3 pt-4" role="search">
          <input
            type="search"
            value={searchQuery}
            aria-label="Search settings"
            placeholder="Search settings..."
            autoComplete="off"
            className="ua-config-input w-full rounded-lg border px-3 py-2 text-sm"
            onChange={(event) => setSearchQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && searchResults.length > 0) {
                onOpenSearchResult(searchResults[0].target);
              } else if (event.key === "Escape" && searchQuery) {
                // Clear the search without also closing the mobile navigation.
                event.preventDefault();
                event.stopPropagation();
                setSearchQuery("");
              }
            }}
          />
        </div>
      )}

      {isSearching && (
        <div className="ua-config-sidebar-nav min-h-0 flex-1 overflow-y-auto px-3 py-4">
          <ConfigSearchResults
            results={searchResults}
            onOpen={onOpenSearchResult}
          />
        </div>
      )}

      <nav
        className="ua-config-sidebar-nav min-h-0 flex-1 overflow-y-auto px-3 py-4"
        aria-label="Configuration sections"
        hidden={isSearching}
      >
        {configurationNavigationItems.length > 0 && (
          <div className="mb-5">
            <div className="ua-config-nav-heading px-3 pb-2 text-xs font-semibold uppercase tracking-wider">
              Settings
            </div>
            <div className="space-y-1">
              {configurationNavigationItems.map(navButton)}
            </div>
          </div>
        )}

        {trackersSection && (
          <div className="mb-5">
            <div className="ua-config-nav-heading px-3 pb-2 text-xs font-semibold uppercase tracking-wider">
              Trackers
            </div>
            <div className="space-y-1">
              {trackersSection &&
                TRACKER_NAVIGATION_GROUPS.map((group) =>
                  navButton({
                    id: `trackers-${group.id}`,
                    label: group.label,
                    tab: "trackers",
                    subTab: group.id,
                    nested: true,
                  }),
                )}
            </div>
          </div>
        )}

        <div>
          <div className="ua-config-nav-heading px-3 pb-2 text-xs font-semibold uppercase tracking-wider">
            Administration
          </div>
          <div className="space-y-1">
            {navButton({
              id: "security",
              label: "Security",
              tab: "security",
            })}
            {navButton({
              id: "access-log",
              label: "Access Log",
              tab: "access-log",
            })}
          </div>
        </div>
      </nav>

      <div
        className={`ua-config-sidebar-footer shrink-0 border-t p-4 ${isMobileLayout ? "" : "hidden"}`}
      >
        <button
          type="button"
          className="ua-config-nav-heading flex w-full items-center justify-between text-left text-xs font-semibold uppercase tracking-wider"
          aria-expanded={isAppearanceOpen}
          aria-controls="config-appearance-controls"
          onClick={() => setIsAppearanceOpen((current) => !current)}
        >
          <span>Appearance</span>
          <span className="text-base leading-none" aria-hidden="true">
            {isAppearanceOpen ? "−" : "+"}
          </span>
        </button>

        {isAppearanceOpen && (
          <div id="config-appearance-controls" className="mt-3">
            <window.UAAppearanceControls
              colorTheme={colorTheme}
              onColorThemeChange={onColorThemeChange}
              interfaceStyle={interfaceStyle}
              onInterfaceStyleChange={onInterfaceStyleChange}
              isDarkMode={isDarkMode}
              onToggleMode={onToggleMode}
              labelClassName="ua-config-service-description"
            />
          </div>
        )}

        <div className="mt-3 grid gap-2">
          <window.UAApiKeyAlerts
            trackers={trackers}
            appBase={APP_BASE}
            onOpenTracker={onOpenTracker}
            placement="sidebar"
          />
          <button
            type="button"
            className={`ua-config-sidebar-action rounded-lg px-3 py-2 text-sm font-semibold ${updateStatus?.update_available ? "ua-update-sidebar-action" : ""}`}
            aria-haspopup="dialog"
            onClick={onOpenUpdate}
          >
            {updateStatus?.update_available ? "Update available" : "Changelog"}
          </button>
          <button
            type="button"
            className="ua-config-sidebar-action rounded-lg px-3 py-2 text-center text-sm font-semibold"
            aria-haspopup="dialog"
            onClick={onOpenHelp}
          >
            Help &amp; Resources
          </button>
          <button
            type="button"
            onClick={onLogout}
            className="ua-config-sidebar-action ua-config-sidebar-action-danger rounded-lg px-3 py-2 text-sm font-semibold"
          >
            Log out
          </button>
        </div>
      </div>
    </div>
  );
}

function ConfigApp() {
  useEffect(() => {
    const root = document.documentElement;
    const viewport = window.visualViewport;
    let animationFrame = 0;

    const updateViewportHeight = () => {
      window.cancelAnimationFrame(animationFrame);
      animationFrame = window.requestAnimationFrame(() => {
        const visibleHeight = Math.round(
          viewport?.height || window.innerHeight,
        );
        if (visibleHeight > 0) {
          root.style.setProperty(
            "--ua-config-viewport-height",
            `${visibleHeight}px`,
          );
        }
      });
    };

    updateViewportHeight();
    window.addEventListener("resize", updateViewportHeight);
    viewport?.addEventListener("resize", updateViewportHeight);
    viewport?.addEventListener("scroll", updateViewportHeight);

    return () => {
      window.cancelAnimationFrame(animationFrame);
      window.removeEventListener("resize", updateViewportHeight);
      viewport?.removeEventListener("resize", updateViewportHeight);
      viewport?.removeEventListener("scroll", updateViewportHeight);
      root.style.removeProperty("--ua-config-viewport-height");
    };
  }, []);

  const [sections, setSections] = useState([]);
  // Keep a ref to the latest sections to avoid stale closures inside async loaders
  const currentSectionsRef = useRef(sections);
  useEffect(() => {
    currentSectionsRef.current = sections;
  }, [sections]);
  const [status, setStatus] = useState({
    text: "Loading config options...",
    type: "info",
  });
  const [isDarkMode, setIsDarkMode] = useState(getStoredTheme);
  const [colorTheme, setColorThemeState] = useState(getStoredColorTheme);
  const [interfaceStyle, setInterfaceStyleState] = useState(
    getStoredInterfaceStyle,
  );
  const [expandedGroups, setExpandedGroups] = useState(new Set());
  const [pendingChanges, setPendingChanges] = useState(new Map());
  const overrideDrafts = useRef(new Map());

  useEffect(() => {
    const resetDrafts = (event) => {
      overrideDrafts.current.delete(String(event.detail?.pathKey || ""));
    };
    window.addEventListener(CONFIG_FIELD_RESET_EVENT, resetDrafts);
    return () =>
      window.removeEventListener(CONFIG_FIELD_RESET_EVENT, resetDrafts);
  }, []);
  const [pendingTorrentClients, setPendingTorrentClients] = useState(new Map());
  const [pendingRemovedTorrentClients, setPendingRemovedTorrentClients] =
    useState(new Set());
  const [pendingRenamedTorrentClients, setPendingRenamedTorrentClients] =
    useState(new Map());
  const [pendingRemovedTrackers, setPendingRemovedTrackers] = useState(
    new Set(),
  );
  const [isSaving, setIsSaving] = useState(false);
  const routing = window.useRoutingSettings(
    apiFetch,
    API_BASE,
    pendingRenamedTorrentClients,
    pendingRemovedTorrentClients,
  );
  const [configWarning, setConfigWarning] = useState("");
  const [activeTab, setActiveTab] = useState(() => {
    try {
      return sessionStorage.getItem("ua_active_tab") || "default";
    } catch (e) {
      return "default";
    }
  });
  const [activeSubTab, setActiveSubTab] = useState(() => {
    try {
      const storedSubTab =
        sessionStorage.getItem("ua_active_subtab") || "general";
      return storedSubTab === "release-preparation" ? "upload" : storedSubTab;
    } catch (e) {
      return "general";
    }
  });
  const [isMobileLayout, setIsMobileLayout] = useState(() =>
    shouldUseMobileConfigLayout(),
  );
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);
  const [isHelpResourcesOpen, setIsHelpResourcesOpen] = useState(false);
  const [isChangelogOpen, setIsChangelogOpen] = useState(false);
  const [updateStatus, setUpdateStatus] = useState(null);
  const [isUpdateStatusOpen, setIsUpdateStatusOpen] = useState(false);
  const [isCheckingForUpdates, setIsCheckingForUpdates] = useState(false);
  const [dismissedUpdateVersion, setDismissedUpdateVersion] = useState(
    () => window.getUADismissedUpdateVersion?.() || "",
  );
  const [torrentClients, setTorrentClients] = useState([]);
  const [trackerCatalog, setTrackerCatalog] = useState({
    defaultTrackers: [],
    trackers: [],
  });
  const [requestedTracker, setRequestedTracker] = useState(null);
  const [searchTarget, setSearchTarget] = useState(null);
  const searchEntries = useMemo(
    () => buildConfigSearchEntries(sections, torrentClients, trackerCatalog),
    [sections, torrentClients, trackerCatalog],
  );
  useEffect(() => {
    if (!searchTarget) return undefined;
    // The page and any collapsed block around the setting may need a few
    // renders to appear; until then only the setting itself is accepted.
    let framesLeft = 10;
    let frame = 0;
    const reveal = () => {
      framesLeft -= 1;
      const { paths } = searchTarget;
      if (revealConfigPath(framesLeft > 0 ? paths.slice(0, 1) : paths)) {
        setSearchTarget(null);
      } else if (framesLeft > 0) {
        frame = window.requestAnimationFrame(reveal);
      } else {
        window.scrollTo(0, 0);
        setSearchTarget(null);
      }
    };
    frame = window.requestAnimationFrame(reveal);
    return () => window.cancelAnimationFrame(frame);
  }, [searchTarget]);
  const trackerDeepLink = useRef(
    new URLSearchParams(window.location.search).get("tracker"),
  );
  const folderPickerResolveRef = useRef(null);
  const [folderPicker, setFolderPicker] = useState(null);
  // Requests that need a password confirmation share one prompt (see
  // uaApiFetch in shared_utils.js).
  const settingsReauthRef = useRef(null);
  const [settingsReauth, setSettingsReauth] = useState(null);
  useEffect(() => {
    window.UAReauthPrompt = ({ totpRequired } = {}) => {
      if (settingsReauthRef.current) return settingsReauthRef.current.promise;
      let resolve;
      const promise = new Promise((done) => {
        resolve = done;
      });
      settingsReauthRef.current = { promise, resolve };
      setSettingsReauth({ totpRequired: Boolean(totpRequired) });
      return promise;
    };
    return () => {
      delete window.UAReauthPrompt;
    };
  }, []);
  const [renameClientSource, setRenameClientSource] = useState("");
  const [clientTestStates, setClientTestStates] = useState(new Map());
  const [prowlarrTestState, setProwlarrTestState] = useState(null);
  const [externalToolStatuses, setExternalToolStatuses] = useState({});
  const [externalToolStatusError, setExternalToolStatusError] = useState("");
  const [isCheckingExternalTools, setIsCheckingExternalTools] = useState(false);
  const [isPendingSummaryOpen, setIsPendingSummaryOpen] = useState(false);
  const pendingSummaryRef = useRef(null);
  const mobileNavGestureRef = useRef(null);
  const suppressMobileNavClickRef = useRef(false);

  useEffect(() => {
    try {
      sessionStorage.setItem("ua_active_tab", activeTab);
      sessionStorage.setItem("ua_active_subtab", activeSubTab);
    } catch (error) {
      // Navigation still works when browser storage is unavailable.
    }
  }, [activeTab, activeSubTab]);

  const visibleUpdateStatus =
    updateStatus?.update_available &&
    updateStatus.latest_version !== dismissedUpdateVersion
      ? updateStatus
      : null;

  useEffect(() => {
    if (!window.loadUAUpdateStatus) return undefined;
    let cancelled = false;
    const loadUpdateStatus = () => {
      if (document.visibilityState === "hidden") return;
      window
        .loadUAUpdateStatus()
        .then((nextStatus) => {
          if (!cancelled) setUpdateStatus(nextStatus);
        })
        .catch(() => {});
    };
    loadUpdateStatus();
    const pollTimer = window.setInterval(loadUpdateStatus, 30 * 60 * 1000);
    document.addEventListener("visibilitychange", loadUpdateStatus);
    return () => {
      cancelled = true;
      window.clearInterval(pollTimer);
      document.removeEventListener("visibilitychange", loadUpdateStatus);
    };
  }, []);

  const checkForUpdatesNow = async () => {
    if (!window.loadUAUpdateStatus || isCheckingForUpdates) return;
    setIsCheckingForUpdates(true);
    try {
      const nextStatus = await window.loadUAUpdateStatus(true);
      setUpdateStatus(nextStatus);
      if (nextStatus?.update_available) {
        storage.remove("ua_dismissed_update_version");
        setDismissedUpdateVersion("");
        setIsHelpResourcesOpen(false);
        setIsUpdateStatusOpen(true);
      }
    } catch (error) {
      setUpdateStatus((currentStatus) => ({
        ...(currentStatus || {}),
        success: false,
        error: error?.message || "Unable to check for updates.",
      }));
    } finally {
      setIsCheckingForUpdates(false);
    }
  };

  const dismissCurrentUpdate = () => {
    const version = updateStatus?.latest_version;
    if (version) {
      window.dismissUAUpdateVersion?.(version);
      setDismissedUpdateVersion(version);
    }
    setIsUpdateStatusOpen(false);
  };

  const openChangelog = () => {
    setIsHelpResourcesOpen(false);
    setIsUpdateStatusOpen(false);
    setIsChangelogOpen(true);
  };

  useEffect(() => {
    const handleColorThemeChange = (event) => {
      setColorThemeState(event.detail?.theme || getStoredColorTheme());
    };
    window.addEventListener("ua-theme-change", handleColorThemeChange);
    return () =>
      window.removeEventListener("ua-theme-change", handleColorThemeChange);
  }, []);

  useEffect(() => {
    const handleInterfaceStyleChange = (event) => {
      setInterfaceStyleState(event.detail?.style || getStoredInterfaceStyle());
    };
    window.addEventListener("ua-shape-change", handleInterfaceStyleChange);
    return () =>
      window.removeEventListener("ua-shape-change", handleInterfaceStyleChange);
  }, []);

  useEffect(() => {
    if (!isPendingSummaryOpen) return undefined;
    const closeWhenOutside = (event) => {
      if (!pendingSummaryRef.current?.contains(event.target)) {
        setIsPendingSummaryOpen(false);
      }
    };
    const closeOnEscape = (event) => {
      if (event.key === "Escape") setIsPendingSummaryOpen(false);
    };
    document.addEventListener("pointerdown", closeWhenOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeWhenOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [isPendingSummaryOpen]);

  const handleColorThemeChange = (themeId) => {
    setColorThemeState(setColorTheme(themeId));
  };
  const handleInterfaceStyleChange = (styleId) => {
    setInterfaceStyleState(setInterfaceStyle(styleId));
  };
  const getSubTabsForSection = (section) => {
    if (section?.section === "DEFAULT") {
      return getDefaultNavigationGroups(section);
    }
    if (section?.section === "TRACKERS") {
      return TRACKER_NAVIGATION_GROUPS;
    }
    return [];
  };

  const setStatusWithClear = (text, type = "info", clearAfterMs = 0) => {
    setStatus({ text, type });
    if (clearAfterMs > 0) {
      window.setTimeout(() => {
        setStatus({ text: "", type: "info" });
      }, clearAfterMs);
    }
  };

  const toggleGroup = (groupKey) => {
    setExpandedGroups((prev) => {
      const next = new Set(prev);
      if (next.has(groupKey)) {
        next.delete(groupKey);
      } else {
        next.add(groupKey);
      }
      return next;
    });
  };

  const navigateTo = (tab, subTab = "") => {
    setRequestedTracker(null);
    setSearchTarget(null);
    setActiveTab(tab);
    setActiveSubTab(subTab);
    setIsMobileNavOpen(false);
  };

  const openTrackerSettings = (name) => {
    const normalized = String(name).toUpperCase();
    navigateTo("trackers", "configured");
    setExpandedGroups(
      (current) => new Set([...current, `TRACKERS/${normalized}`]),
    );
    setRequestedTracker({ name: normalized });
  };

  const openSearchResult = (target) => {
    navigateTo(target.tab, target.subTab);
    if (target.expand) {
      setExpandedGroups((current) => new Set([...current, target.expand]));
    }
    if (target.tracker) {
      // Clears the tracker filters, which could hide the requested tracker.
      setRequestedTracker({ name: target.tracker, skipFocus: true });
    }
    setSearchTarget({ ...target });
  };

  const updateSavedApiKeyStatus = (name, expiry) => {
    setTrackerCatalog((current) => ({
      ...current,
      trackers: current.trackers.map((tracker) =>
        tracker.name.toUpperCase() === name
          ? { ...tracker, api_key_expiry: expiry }
          : tracker,
      ),
    }));
  };

  useEffect(() => {
    let resizeTimer;
    const handleResize = () => {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        const mobile = shouldUseMobileConfigLayout();
        setIsMobileLayout(mobile);
        if (!mobile) setIsMobileNavOpen(false);
      }, 100);
    };
    window.addEventListener("resize", handleResize);
    return () => {
      window.clearTimeout(resizeTimer);
      window.removeEventListener("resize", handleResize);
    };
  }, []);

  useEffect(() => {
    if (!isMobileNavOpen) return undefined;
    const previousOverflow = document.body.style.overflow;
    const closeOnEscape = (event) => {
      if (event.key === "Escape") setIsMobileNavOpen(false);
    };
    document.body.style.overflow = "hidden";
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [isMobileNavOpen]);

  const startMobileNavGesture = (event) => {
    if (event.pointerType === "mouse" || !isMobileLayout) {
      return;
    }
    if (
      event.target.closest("input, select, textarea, [contenteditable='true']")
    ) {
      return;
    }
    mobileNavGestureRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  };

  const moveMobileNavGesture = (event) => {
    const gesture = mobileNavGestureRef.current;
    if (!gesture || gesture.pointerId !== event.pointerId) return;
    const horizontalDistance = event.clientX - gesture.startX;
    const verticalDistance = event.clientY - gesture.startY;
    if (
      Math.abs(horizontalDistance) > 12 &&
      Math.abs(horizontalDistance) > Math.abs(verticalDistance)
    ) {
      event.preventDefault();
    }
  };

  const finishMobileNavGesture = (event) => {
    const gesture = mobileNavGestureRef.current;
    if (!gesture || gesture.pointerId !== event.pointerId) return;
    mobileNavGestureRef.current = null;

    const horizontalDistance = event.clientX - gesture.startX;
    const verticalDistance = event.clientY - gesture.startY;
    const isDeliberateHorizontalSwipe =
      Math.abs(horizontalDistance) >= 72 &&
      Math.abs(verticalDistance) <= 56 &&
      Math.abs(horizontalDistance) > Math.abs(verticalDistance) * 1.25;
    if (!isDeliberateHorizontalSwipe) return;

    if (horizontalDistance < 0) {
      suppressMobileNavClickRef.current = true;
      setIsMobileNavOpen(false);
      window.setTimeout(() => {
        suppressMobileNavClickRef.current = false;
      }, 250);
    }
  };

  const cancelMobileNavGesture = () => {
    mobileNavGestureRef.current = null;
  };

  const suppressClickAfterMobileNavSwipe = (event) => {
    if (!suppressMobileNavClickRef.current) return;
    event.preventDefault();
    event.stopPropagation();
    suppressMobileNavClickRef.current = false;
  };

  const loadTrackerCatalog = async () => {
    const response = await apiFetch(`${API_BASE}/trackers`);
    const data = await response.json();
    if (!data.success) {
      throw new Error(data.error || "Failed to load tracker catalogue");
    }
    for (const tracker of data.trackers || []) {
      const trackerName = String(tracker.name || "").toUpperCase();
      const displayName = String(tracker.display_name || "").trim();
      if (trackerName && displayName) {
        trackerNameMap[trackerName] = displayName;
      }
    }
    setTrackerCatalog({
      defaultTrackers: data.default_trackers || [],
      trackers: data.trackers || [],
    });
  };

  const loadConfigOptions = async (isRetry = false, remaining = null) => {
    try {
      setStatus({
        text: isRetry ? "Retrying..." : "Loading config options...",
        type: "info",
      });
      const response = await apiFetch(`${API_BASE}/config_options`);
      const data = await response.json();
      if (!data.success) {
        throw new Error(data.error || "Failed to load config options");
      }
      const newSections = data.sections || [];
      // A late removal can fail after the fields and client names committed.
      // Restore their new baselines while retaining the outstanding removals.
      if (remaining) {
        for (const section of newSections) {
          const removing = remaining[section.section];
          if (!removing) continue;
          const prior = sections.find((s) => s.section === section.section);
          for (const item of section.items || []) {
            if (!removing.has(item.key)) continue;
            item.previousSource = item.source;
            item.source = "removing";
            item.wasDefaultBeforeRemoval = prior?.items?.find(
              (old) => old.key === item.key,
            )?.wasDefaultBeforeRemoval;
          }
        }
      }
      overrideDrafts.current.clear();
      const fallbackSection =
        newSections.find((section) => section.section === "DEFAULT") ||
        newSections[0];
      setSections(newSections);
      setPendingChanges(new Map());
      setPendingTorrentClients(new Map());
      setPendingRemovedTorrentClients(remaining?.TORRENT_CLIENTS ?? new Set());
      setPendingRenamedTorrentClients(new Map());
      setPendingRemovedTrackers(remaining?.TRACKERS ?? new Set());
      setClientTestStates(new Map());
      setProwlarrTestState(null);
      setRenameClientSource("");
      setConfigWarning(data.config_warning || "");
      setStatus({ text: "", type: "info" });

      // Restore tab state after operations (preserve which section/tab the user was on)
      let didRestoreTab = false;
      try {
        const storedActive = sessionStorage.getItem("ua_active_tab");
        const storedSub = sessionStorage.getItem("ua_active_subtab");
        if (storedActive && newSections.length > 0) {
          setActiveTab(storedActive);
          const activeSection = newSections.find(
            (section) => section.section.toLowerCase() === storedActive,
          );
          const subTabs = activeSection
            ? getSubTabsForSection(activeSection)
            : [];
          if (storedSub && subTabs.some((s) => s.id === storedSub)) {
            setActiveSubTab(storedSub);
          } else if (subTabs.length > 0) {
            setActiveSubTab(subTabs[0].id);
          } else {
            setActiveSubTab("");
          }
          didRestoreTab = true;
        }
      } catch (e) {
        // ignore storage errors
      }

      // Load torrent clients
      try {
        const clientsResponse = await apiFetch(`${API_BASE}/torrent_clients`);
        const clientsData = await clientsResponse.json();
        if (clientsData.success) {
          setTorrentClients(clientsData.clients || []);
        }
      } catch (error) {
        console.warn("Failed to load torrent clients:", error);
        setTorrentClients([]);
      }

      try {
        await loadTrackerCatalog();
      } catch (error) {
        console.warn("Failed to load tracker catalogue:", error);
        setTrackerCatalog({ defaultTrackers: [], trackers: [] });
      }

      // Only set default tabs if we don't have any sections loaded yet
      const currentlyHaveSections =
        currentSectionsRef &&
        currentSectionsRef.current &&
        currentSectionsRef.current.length
          ? currentSectionsRef.current.length
          : sections
            ? sections.length
            : 0;
      if (currentlyHaveSections === 0 && newSections.length > 0) {
        // If we restored a tab from sessionStorage above, don't override it.
        if (!didRestoreTab) {
          setActiveTab(fallbackSection.section.toLowerCase());
          // Set first sub-tab if available
          const subTabs = getSubTabsForSection(fallbackSection);
          if (subTabs.length > 0) {
            setActiveSubTab(subTabs[0].id);
          }
        }
      } else if (newSections.length > 0) {
        // Validate that current active tab still exists
        const currentTabExists =
          activeTab === "security" ||
          activeTab === "access-log" ||
          newSections.some(
            (section) => section.section.toLowerCase() === activeTab,
          );
        if (!currentTabExists) {
          // Reset to first tab if current tab no longer exists
          setActiveTab(fallbackSection.section.toLowerCase());
          const subTabs = getSubTabsForSection(fallbackSection);
          if (subTabs.length > 0) {
            setActiveSubTab(subTabs[0].id);
          } else {
            setActiveSubTab("");
          }
        } else {
          // Validate that current sub-tab still exists for the active tab
          const activeSection = newSections.find(
            (section) => section.section.toLowerCase() === activeTab,
          );
          if (activeSection) {
            const subTabs = getSubTabsForSection(activeSection);
            const currentSubTabExists = subTabs.some(
              (subTab) => subTab.id === activeSubTab,
            );
            if (!currentSubTabExists && subTabs.length > 0) {
              setActiveSubTab(subTabs[0].id);
            } else if (!currentSubTabExists) {
              setActiveSubTab("");
            }
          }
        }
      }
      if (trackerDeepLink.current) {
        const name = trackerDeepLink.current.toUpperCase();
        trackerDeepLink.current = null;
        const trackerSection = newSections.find(
          (section) => section.section === "TRACKERS",
        );
        if (
          trackerSection?.items?.some((item) => item.key.toUpperCase() === name)
        ) {
          openTrackerSettings(name);
        }
        const url = new URL(window.location.href);
        url.searchParams.delete("tracker");
        window.history.replaceState(window.history.state, "", url);
      }
      return true;
    } catch (error) {
      setStatus({
        text: error.message || "Failed to load config options",
        type: "error",
      });
      return false;
    }
  };

  const discardAllChanges = async () => {
    const confirmed = await showConfirmModal({
      title: "Discard unsaved changes",
      message:
        "Discard every pending configuration change and restore the last saved values?",
      confirmLabel: "Discard Changes",
      returnFocusSelector: '[aria-controls="pending-change-summary"]',
    });
    if (!confirmed) return;
    const fieldPathsToReset = Array.from(pendingChanges.keys());
    const requiresStructuralReload =
      pendingTorrentClients.size > 0 ||
      pendingRenamedTorrentClients.size > 0 ||
      pendingRemovedTorrentClients.size > 0 ||
      pendingRemovedTrackers.size > 0;
    setIsPendingSummaryOpen(false);

    if (requiresStructuralReload) {
      const didReload = await loadConfigOptions();
      if (!didReload) return;
    } else {
      setPendingChanges(new Map());
    }

    routing.discard();
    overrideDrafts.current.clear();

    fieldPathsToReset.forEach((pathKey) => {
      window.dispatchEvent(
        new CustomEvent(CONFIG_FIELD_RESET_EVENT, {
          detail: { pathKey },
        }),
      );
    });
    setStatusWithClear("Unsaved changes discarded.", "info", 2500);
  };

  const onValueChange = (path, value, meta) => {
    const pathKey = path.join("/");
    const matchesOriginalValue =
      value === meta.originalValue ||
      (Array.isArray(value) &&
        Array.isArray(meta.originalValue) &&
        value.length === meta.originalValue.length &&
        value.every((entry, index) => entry === meta.originalValue[index]));
    if (path[0] === "DEFAULT" && EXTERNAL_TOOL_KEYS.includes(path[1])) {
      setExternalToolStatuses((currentStatuses) => {
        if (!currentStatuses[path[1]]) return currentStatuses;
        const next = { ...currentStatuses };
        delete next[path[1]];
        return next;
      });
      setExternalToolStatusError("");
    }
    if (path[0] === "TORRENT_CLIENTS" && path[1]) {
      setClientTestStates((currentStates) => {
        const stateKey = String(path[1]).toLowerCase();
        if (!currentStates.has(stateKey)) return currentStates;
        const next = new Map(currentStates);
        next.delete(stateKey);
        return next;
      });
    }
    setPendingChanges((prev) => {
      const next = new Map(prev);
      if (meta.readOnly) {
        return prev;
      }
      if (meta.isSensitive && meta.isRedacted) {
        next.delete(pathKey);
        return next;
      }
      if (matchesOriginalValue && !meta.removeKey) {
        next.delete(pathKey);
      } else {
        next.set(pathKey, {
          path,
          value,
          originalValue: meta.originalValue,
          removeKey: Boolean(meta.removeKey),
        });
      }
      return next;
    });
  };

  const addPendingTorrentClient = (clientName, templateName) => {
    const torrentSection = sections.find(
      (section) => section.section === "TORRENT_CLIENTS",
    );
    const templateItem = torrentSection?.items?.find(
      (item) => item.key === templateName,
    );
    if (!templateItem) {
      throw new Error("The selected torrent client template is unavailable.");
    }

    const cloneExampleTemplate = (item) => {
      const clone = JSON.parse(JSON.stringify(item));
      if (Array.isArray(clone.children)) {
        clone.children = clone.children.map(cloneExampleTemplate);
      } else if (Object.prototype.hasOwnProperty.call(clone, "example_value")) {
        clone.value = clone.example_value;
      }
      clone.source = "example";
      return clone;
    };
    const pendingItem = cloneExampleTemplate(templateItem);
    pendingItem.key = clientName;
    pendingItem.source = "pending";
    setSections((currentSections) =>
      currentSections.map((section) =>
        section.section === "TORRENT_CLIENTS"
          ? { ...section, items: [...section.items, pendingItem] }
          : section,
      ),
    );
    setTorrentClients((currentClients) =>
      [...currentClients, clientName].sort((left, right) =>
        String(left).localeCompare(String(right)),
      ),
    );
    setPendingTorrentClients((currentClients) => {
      const next = new Map(currentClients);
      next.set(clientName, templateName);
      return next;
    });
    setExpandedGroups((currentGroups) => {
      const next = new Set(currentGroups);
      next.add(`TORRENT_CLIENTS/${clientName}`);
      return next;
    });
    setStatusWithClear(
      `${clientName} added locally. Save Config to keep it.`,
      "info",
      2500,
    );
  };

  const removePendingTorrentClient = (clientName) => {
    const normalizedName = String(clientName).toLowerCase();
    setSections((currentSections) =>
      currentSections.map((section) =>
        section.section === "TORRENT_CLIENTS"
          ? {
              ...section,
              items: section.items.filter(
                (item) =>
                  !(
                    item.source === "pending" &&
                    String(item.key).toLowerCase() === normalizedName
                  ),
              ),
            }
          : section,
      ),
    );
    setTorrentClients((currentClients) =>
      currentClients.filter(
        (name) => String(name).toLowerCase() !== normalizedName,
      ),
    );
    setPendingTorrentClients((currentClients) => {
      const next = new Map(currentClients);
      for (const name of next.keys()) {
        if (String(name).toLowerCase() === normalizedName) next.delete(name);
      }
      return next;
    });
    setPendingChanges((currentChanges) => {
      const next = new Map(currentChanges);
      const pathPrefix = `TORRENT_CLIENTS/${clientName}/`.toLowerCase();
      for (const pathKey of next.keys()) {
        if (String(pathKey).toLowerCase().startsWith(pathPrefix)) {
          next.delete(pathKey);
        }
      }
      return next;
    });
    setExpandedGroups((currentGroups) => {
      const next = new Set(currentGroups);
      next.delete(`TORRENT_CLIENTS/${clientName}`);
      return next;
    });
  };

  const findConfigItem = (items, targetKey) => {
    for (const item of items || []) {
      if (item.key === targetKey && !item.children?.length) return item;
      const nested = findConfigItem(item.children, targetKey);
      if (nested) return nested;
    }
    return null;
  };

  const getEffectiveDefaultValue = (key) => {
    const pendingPath = `DEFAULT/${key}`;
    if (pendingChanges.has(pendingPath)) {
      return pendingChanges.get(pendingPath).value;
    }
    const defaultSection = sections.find(
      (section) => section.section === "DEFAULT",
    );
    return findConfigItem(defaultSection?.items, key)?.value;
  };

  const checkExternalTools = async () => {
    if (isCheckingExternalTools) return;
    setIsCheckingExternalTools(true);
    setExternalToolStatusError("");
    try {
      const paths = Object.fromEntries(
        EXTERNAL_TOOL_KEYS.map((key) => [
          key,
          String(getEffectiveDefaultValue(key) ?? ""),
        ]),
      );
      const response = await apiFetch(`${API_BASE}/external_tools_status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paths }),
      });
      const payload = await response.json();
      if (!response.ok || !payload.success) {
        throw new Error(payload.error || "Unable to check external tools");
      }
      setExternalToolStatuses(payload.statuses || {});
    } catch (error) {
      setExternalToolStatusError(
        error?.message || "Unable to check external tools.",
      );
    } finally {
      setIsCheckingExternalTools(false);
    }
  };

  const editorValueForRuntime = (rawValue, currentValue) => {
    if (Array.isArray(currentValue)) {
      if (Array.isArray(rawValue)) return rawValue;
      try {
        const parsed = JSON.parse(String(rawValue));
        return Array.isArray(parsed) ? parsed : currentValue;
      } catch (_error) {
        return currentValue;
      }
    }
    if (typeof currentValue === "boolean") {
      if (typeof rawValue === "boolean") return rawValue;
      return String(rawValue).trim().toLowerCase() === "true";
    }
    if (typeof currentValue === "number") {
      const parsed = Number(rawValue);
      return Number.isNaN(parsed) ? currentValue : parsed;
    }
    if (
      currentValue &&
      typeof currentValue === "object" &&
      !Array.isArray(currentValue)
    ) {
      if (rawValue && typeof rawValue === "object") return rawValue;
      try {
        const parsed = JSON.parse(String(rawValue));
        return parsed && typeof parsed === "object" ? parsed : currentValue;
      } catch (_error) {
        return currentValue;
      }
    }
    return rawValue === null || rawValue === undefined ? "" : String(rawValue);
  };

  const replaceClientNameInValue = (value, oldName, newName) => {
    const oldNormalized = String(oldName).toLowerCase();
    if (Array.isArray(value)) {
      return value.map((entry) =>
        typeof entry === "string" && entry.toLowerCase() === oldNormalized
          ? newName
          : entry,
      );
    }
    if (typeof value === "string") {
      if (value.toLowerCase() === oldNormalized) return newName;
      try {
        const parsed = JSON.parse(value);
        if (Array.isArray(parsed)) {
          return replaceClientNameInValue(parsed, oldName, newName);
        }
      } catch (_error) {
        // Plain client names are expected here as well as JSON list values.
      }
    }
    return value;
  };

  const effectiveTorrentClientConfig = (clientName) => {
    const torrentSection = sections.find(
      (section) => section.section === "TORRENT_CLIENTS",
    );
    const clientItem = torrentSection?.items?.find(
      (item) =>
        String(item.key).toLowerCase() === String(clientName).toLowerCase(),
    );
    if (!clientItem) return null;

    const buildObject = (items, pathParts) => {
      const result = {};
      for (const item of items || []) {
        if (Array.isArray(item.children)) {
          result[item.key] = buildObject(item.children, [
            ...pathParts,
            item.key,
          ]);
          continue;
        }
        const update = pendingChanges.get([...pathParts, item.key].join("/"));
        result[item.key] = update
          ? editorValueForRuntime(update.value, item.value)
          : item.value;
      }
      return result;
    };

    return buildObject(clientItem.children, ["TORRENT_CLIENTS", clientName]);
  };

  const renameTorrentClient = (currentName, newName) => {
    const torrentSection = sections.find(
      (section) => section.section === "TORRENT_CLIENTS",
    );
    const sourceItem = torrentSection?.items?.find(
      (item) =>
        String(item.key).toLowerCase() === String(currentName).toLowerCase(),
    );
    if (!sourceItem) {
      setStatusWithClear(
        "The selected torrent client is unavailable.",
        "error",
      );
      return;
    }

    const referenceKeys = [
      "default_torrent_client",
      "injecting_client_list",
      "searching_client_list",
    ];
    const referenceUpdates = new Map();
    for (const key of referenceKeys) {
      const currentValue = getEffectiveDefaultValue(key);
      const nextValue = replaceClientNameInValue(
        currentValue,
        currentName,
        newName,
      );
      if (JSON.stringify(nextValue) !== JSON.stringify(currentValue)) {
        referenceUpdates.set(key, nextValue);
      }
    }

    const updateReferenceItems = (items) =>
      (items || []).map((item) => {
        if (Array.isArray(item.children)) {
          return { ...item, children: updateReferenceItems(item.children) };
        }
        return referenceUpdates.has(item.key)
          ? { ...item, value: referenceUpdates.get(item.key) }
          : item;
      });

    const originalName = sourceItem.renamedFrom || currentName;
    setSections((currentSections) =>
      currentSections.map((section) => {
        if (section.section === "TORRENT_CLIENTS") {
          return {
            ...section,
            items: section.items.map((item) =>
              String(item.key).toLowerCase() ===
              String(currentName).toLowerCase()
                ? {
                    ...item,
                    key: newName,
                    source: item.source === "pending" ? "pending" : "renaming",
                    renamedFrom:
                      item.source === "pending" ? undefined : originalName,
                  }
                : item,
            ),
          };
        }
        if (section.section === "DEFAULT") {
          return { ...section, items: updateReferenceItems(section.items) };
        }
        return section;
      }),
    );

    setPendingChanges((currentChanges) => {
      const next = new Map();
      const oldPrefix = `TORRENT_CLIENTS/${currentName}/`.toLowerCase();
      for (const [pathKey, update] of currentChanges) {
        if (String(pathKey).toLowerCase().startsWith(oldPrefix)) {
          const nextPath = [...update.path];
          nextPath[1] = newName;
          next.set(nextPath.join("/"), { ...update, path: nextPath });
        } else {
          next.set(pathKey, update);
        }
      }
      for (const [key, value] of referenceUpdates) {
        const path = ["DEFAULT", key];
        next.set(path.join("/"), { path, value });
      }
      return next;
    });

    if (sourceItem.source === "pending") {
      setPendingTorrentClients((currentClients) => {
        const next = new Map(currentClients);
        const templateName = next.get(currentName);
        next.delete(currentName);
        next.set(newName, templateName);
        return next;
      });
    } else {
      setPendingRenamedTorrentClients((currentRenames) => {
        const next = new Map(currentRenames);
        next.set(originalName, newName);
        return next;
      });
    }

    setTorrentClients((currentClients) =>
      currentClients
        .map((name) =>
          String(name).toLowerCase() === String(currentName).toLowerCase()
            ? newName
            : name,
        )
        .sort((left, right) => String(left).localeCompare(String(right))),
    );
    setExpandedGroups((currentGroups) => {
      const next = new Set(currentGroups);
      next.delete(`TORRENT_CLIENTS/${currentName}`);
      next.add(`TORRENT_CLIENTS/${newName}`);
      return next;
    });
    setClientTestStates((currentStates) => {
      const next = new Map(currentStates);
      next.delete(String(currentName).toLowerCase());
      return next;
    });
    setRenameClientSource("");
    setStatusWithClear(
      `${currentName} will be renamed to ${newName} when you save.`,
      "info",
      3000,
    );
  };

  const undoRenameTorrentClient = (originalName, currentName) => {
    const currentNormalized = String(currentName).toLowerCase();
    const referenceKeys = new Set([
      "default_torrent_client",
      "injecting_client_list",
      "searching_client_list",
    ]);
    const restoreReferenceItems = (items) =>
      (items || []).map((item) => {
        if (Array.isArray(item.children)) {
          return { ...item, children: restoreReferenceItems(item.children) };
        }
        return referenceKeys.has(item.key)
          ? {
              ...item,
              value: replaceClientNameInValue(
                item.value,
                currentName,
                originalName,
              ),
            }
          : item;
      });

    setSections((currentSections) =>
      currentSections.map((section) => {
        if (section.section === "TORRENT_CLIENTS") {
          return {
            ...section,
            items: section.items.map((item) =>
              String(item.key).toLowerCase() === currentNormalized
                ? {
                    ...item,
                    key: originalName,
                    source: "config",
                    renamedFrom: undefined,
                  }
                : item,
            ),
          };
        }
        if (section.section === "DEFAULT") {
          return { ...section, items: restoreReferenceItems(section.items) };
        }
        return section;
      }),
    );
    setPendingChanges((currentChanges) => {
      const next = new Map();
      const currentPrefix = `TORRENT_CLIENTS/${currentName}/`.toLowerCase();
      for (const [pathKey, update] of currentChanges) {
        if (
          Array.isArray(update.path) &&
          update.path[0] === "DEFAULT" &&
          referenceKeys.has(update.path[1])
        ) {
          continue;
        }
        if (String(pathKey).toLowerCase().startsWith(currentPrefix)) {
          const nextPath = [...update.path];
          nextPath[1] = originalName;
          next.set(nextPath.join("/"), { ...update, path: nextPath });
        } else {
          next.set(pathKey, update);
        }
      }
      return next;
    });
    setPendingRenamedTorrentClients((currentRenames) => {
      const next = new Map(currentRenames);
      for (const name of next.keys()) {
        if (String(name).toLowerCase() === String(originalName).toLowerCase()) {
          next.delete(name);
        }
      }
      return next;
    });
    setTorrentClients((currentClients) =>
      currentClients
        .map((name) =>
          String(name).toLowerCase() === currentNormalized
            ? originalName
            : name,
        )
        .sort((left, right) => String(left).localeCompare(String(right))),
    );
    setExpandedGroups((currentGroups) => {
      const next = new Set(currentGroups);
      next.delete(`TORRENT_CLIENTS/${currentName}`);
      next.add(`TORRENT_CLIENTS/${originalName}`);
      return next;
    });
    setClientTestStates((currentStates) => {
      const next = new Map(currentStates);
      next.delete(currentNormalized);
      return next;
    });
    setRenameClientSource("");
  };

  const testTorrentClient = async (clientName) => {
    const clientConfig = effectiveTorrentClientConfig(clientName);
    if (!clientConfig) {
      setStatusWithClear(
        "The selected torrent client is unavailable.",
        "error",
      );
      return;
    }
    const stateKey = String(clientName).toLowerCase();
    setClientTestStates((currentStates) => {
      const next = new Map(currentStates);
      next.set(stateKey, {
        status: "loading",
        message: "Testing connection...",
      });
      return next;
    });
    try {
      const response = await apiFetch(
        `${API_BASE}/config_test_torrent_client`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: clientName,
            // Saved credentials arrive as <REDACTED>; the server fills them
            // in from this saved client (its pre-rename name, if renamed).
            saved_name:
              sections
                .find((section) => section.section === "TORRENT_CLIENTS")
                ?.items?.find(
                  (item) =>
                    String(item.key).toLowerCase() ===
                    String(clientName).toLowerCase(),
                )?.renamedFrom || clientName,
            config: clientConfig,
          }),
        },
      );
      const data = await response.json();
      setClientTestStates((currentStates) => {
        const next = new Map(currentStates);
        next.set(stateKey, {
          status: data.success ? "success" : "error",
          message: data.success
            ? data.message || "Connection successful"
            : data.error || "Connection failed",
        });
        return next;
      });
    } catch (error) {
      setClientTestStates((currentStates) => {
        const next = new Map(currentStates);
        next.set(stateKey, {
          status: "error",
          message: error.message || "Connection failed",
        });
        return next;
      });
    }
  };

  const testProwlarr = async () => {
    const url = String(getEffectiveDefaultValue("prowlarr_url") || "").trim();
    const apiKey = String(
      getEffectiveDefaultValue("prowlarr_api_key") || "",
    ).trim();
    if (!url || !apiKey) {
      setProwlarrTestState({
        status: "error",
        message: "Enter both the Prowlarr URL and API key.",
      });
      return;
    }
    setProwlarrTestState({
      status: "loading",
      message: "Testing connection…",
    });
    try {
      const response = await apiFetch(`${API_BASE}/config_test_prowlarr`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, api_key: apiKey }),
      });
      const data = await response.json();
      setProwlarrTestState({
        status: data.success ? "success" : "error",
        message: data.success
          ? data.message || "Connection successful"
          : data.error || "Connection failed",
      });
    } catch (error) {
      setProwlarrTestState({
        status: "error",
        message: error.message || "Connection failed",
      });
    }
  };

  const torrentClientReferences = (clientName) => {
    const normalizedName = String(clientName).trim().toLowerCase();
    const references = [];
    const fields = [
      ["default_torrent_client", "Default Torrent Client"],
      ["injecting_client_list", "Injecting Client List"],
      ["searching_client_list", "Searching Client List"],
    ];
    for (const [key, label] of fields) {
      const value = getEffectiveDefaultValue(key);
      const names = Array.isArray(value)
        ? value
        : String(value || "")
            .replace(/^\[|\]$/g, "")
            .split(",")
            .map((name) => name.replace(/^['"]|['"]$/g, "").trim());
      if (
        names.some(
          (name) => String(name).trim().toLowerCase() === normalizedName,
        )
      ) {
        references.push(label);
      }
    }
    return references;
  };

  const removeTorrentClient = async (clientName) => {
    const references = torrentClientReferences(clientName);
    if (references.length > 0) {
      setStatusWithClear(
        `${clientName} is still used by ${references.join(", ")}. Update Client Selection before removing it.`,
        "error",
        5000,
      );
      return;
    }
    const confirmed = await showConfirmModal({
      title: "Remove torrent client",
      message: `Remove ${clientName} when the configuration is next saved?`,
      confirmLabel: "Remove Client",
    });
    if (!confirmed) return;

    const normalizedName = String(clientName).toLowerCase();
    setSections((currentSections) =>
      currentSections.map((section) =>
        section.section === "TORRENT_CLIENTS"
          ? {
              ...section,
              items: section.items.map((item) =>
                String(item.key).toLowerCase() === normalizedName
                  ? {
                      ...item,
                      previousSource: item.source,
                      source: "removing",
                    }
                  : item,
              ),
            }
          : section,
      ),
    );
    setPendingRemovedTorrentClients((currentClients) => {
      const next = new Set(currentClients);
      next.add(clientName);
      return next;
    });
    setPendingChanges((currentChanges) => {
      const next = new Map(currentChanges);
      const pathPrefix = `TORRENT_CLIENTS/${clientName}/`.toLowerCase();
      for (const pathKey of next.keys()) {
        if (String(pathKey).toLowerCase().startsWith(pathPrefix)) {
          next.delete(pathKey);
        }
      }
      return next;
    });
  };

  const undoRemoveTorrentClient = (clientName) => {
    const normalizedName = String(clientName).toLowerCase();
    setSections((currentSections) =>
      currentSections.map((section) =>
        section.section === "TORRENT_CLIENTS"
          ? {
              ...section,
              items: section.items.map((item) =>
                String(item.key).toLowerCase() === normalizedName &&
                item.source === "removing"
                  ? {
                      ...item,
                      source: item.previousSource || "config",
                      previousSource: null,
                    }
                  : item,
              ),
            }
          : section,
      ),
    );
    setPendingRemovedTorrentClients((currentClients) => {
      const next = new Set(currentClients);
      for (const name of next) {
        if (String(name).toLowerCase() === normalizedName) next.delete(name);
      }
      return next;
    });
  };

  const removeTracker = (trackerName, wasDefault = false) => {
    const normalizedName = String(trackerName).toUpperCase();
    setSections((currentSections) =>
      currentSections.map((section) =>
        section.section === "TRACKERS"
          ? {
              ...section,
              items: section.items.map((item) =>
                String(item.key).toUpperCase() === normalizedName
                  ? {
                      ...item,
                      previousSource: item.source,
                      source: "removing",
                      wasDefaultBeforeRemoval: wasDefault,
                    }
                  : item,
              ),
            }
          : section,
      ),
    );
    setPendingRemovedTrackers((currentTrackers) => {
      const next = new Set(currentTrackers);
      next.add(normalizedName);
      return next;
    });
    setPendingChanges((currentChanges) => {
      const next = new Map(currentChanges);
      const pathPrefix = `TRACKERS/${normalizedName}/`.toLowerCase();
      for (const pathKey of next.keys()) {
        if (String(pathKey).toLowerCase().startsWith(pathPrefix)) {
          next.delete(pathKey);
        }
      }
      return next;
    });
    setStatusWithClear(
      `${trackerName} will be removed when you save.`,
      "info",
      3000,
    );
  };

  const undoRemoveTracker = (trackerName) => {
    const normalizedName = String(trackerName).toUpperCase();
    setSections((currentSections) =>
      currentSections.map((section) =>
        section.section === "TRACKERS"
          ? {
              ...section,
              items: section.items.map((item) =>
                String(item.key).toUpperCase() === normalizedName &&
                item.source === "removing"
                  ? {
                      ...item,
                      source: item.previousSource || "config",
                      previousSource: null,
                      wasDefaultBeforeRemoval: false,
                    }
                  : item,
              ),
            }
          : section,
      ),
    );
    setPendingRemovedTrackers((currentTrackers) => {
      const next = new Set(currentTrackers);
      for (const name of next) {
        if (String(name).toUpperCase() === normalizedName) next.delete(name);
      }
      return next;
    });
  };

  const getDuplicateImageHostSelections = () => {
    const selections = new Map();
    const collectImageHosts = (items) => {
      for (const item of items || []) {
        if (item.children?.length) collectImageHosts(item.children);
        if (item.key?.startsWith("img_host_")) {
          selections.set(
            item.key,
            String(item.value || "")
              .trim()
              .toLowerCase(),
          );
        }
      }
    };
    sections.forEach((section) => collectImageHosts(section.items));
    for (const update of pendingChanges.values()) {
      const fieldKey = String(update.path?.[update.path.length - 1] || "");
      if (fieldKey.startsWith("img_host_")) {
        selections.set(
          fieldKey,
          String(update.value || "")
            .trim()
            .toLowerCase(),
        );
      }
    }

    const prioritiesByHost = new Map();
    for (const [fieldKey, host] of selections) {
      if (!host) continue;
      const priorities = prioritiesByHost.get(host) || [];
      priorities.push(fieldKey);
      prioritiesByHost.set(host, priorities);
    }
    return Array.from(prioritiesByHost.entries()).filter(
      ([, priorities]) => priorities.length > 1,
    );
  };

  const saveAllChanges = async () => {
    if (pendingChangeCount === 0) {
      setStatusWithClear("No changes to save.", "warn", 1500);
      return;
    }
    const hasPendingImageHostChange = Array.from(pendingChanges.values()).some(
      (update) =>
        String(update.path?.[update.path.length - 1] || "").startsWith(
          "img_host_",
        ),
    );
    if (hasPendingImageHostChange) {
      const duplicateImageHosts = getDuplicateImageHostSelections();
      if (duplicateImageHosts.length) {
        const duplicateSummary = duplicateImageHosts
          .map(([host, priorities]) => {
            const hostLabel = IMAGE_HOST_LABELS[host] || host;
            const priorityLabels = priorities.map(
              (fieldKey) => `Image Host ${fieldKey.replace("img_host_", "")}`,
            );
            return `${hostLabel} (${priorityLabels.join(", ")})`;
          })
          .join("; ");
        setStatusWithClear(
          `Each image host can only be selected once. Resolve: ${duplicateSummary}.`,
          "error",
          6000,
        );
        return;
      }
    }
    if (routing.blockedRemoval) {
      setStatusWithClear(
        "Remove the routing card for " +
          routing.blockedRemoval +
          " before deleting this client.",
        "error",
        5000,
      );
      return;
    }
    for (const clientName of pendingRemovedTorrentClients) {
      const references = torrentClientReferences(clientName);
      if (references.length > 0) {
        setStatusWithClear(
          `${clientName} is still used by ${references.join(", ")}. Update Client Selection before saving its removal.`,
          "error",
          5000,
        );
        return;
      }
    }
    setIsSaving(true);
    setStatusWithClear(
      `Saving ${pendingChangeCount} change${pendingChangeCount === 1 ? "" : "s"}...`,
      "info",
    );
    const pending = Array.from(pendingChanges.values());
    // A request can commit even if the response never reaches this page.
    const clientsMayChange =
      pendingRenamedTorrentClients.size > 0 ||
      pendingTorrentClients.size > 0 ||
      pendingRemovedTorrentClients.size > 0 ||
      pending.some((change) => change.path[0] === "TORRENT_CLIENTS");
    let routingPending = routing.dirty;
    const remaining = {
      TORRENT_CLIENTS: new Set(pendingRemovedTorrentClients),
      TRACKERS: new Set(pendingRemovedTrackers),
    };
    let committed = false;
    try {
      const clients = window.UAConfigSave.clientOperations(
        pendingRenamedTorrentClients,
        pendingTorrentClients,
      );

      // Some updates may target keys inside subsections that only exist in the example-config.
      // Ensure we create an empty subsection object in the user's config first so subsequent
      // nested updates succeed. Collect unique subsection creations needed.
      const toCreate = [];
      const createdKeys = new Set();
      for (const update of pending) {
        if (Array.isArray(update.path) && update.path.length >= 2) {
          const sectionName = String(update.path[0]);
          const subsectionName = String(update.path[1]);
          const section = sections.find(
            (s) =>
              s.section &&
              String(s.section).toLowerCase() === sectionName.toLowerCase(),
          );
          if (section && Array.isArray(section.items)) {
            const subsectionItem = section.items.find(
              (it) =>
                it.key &&
                String(it.key).toUpperCase() === subsectionName.toUpperCase(),
            );
            if (
              subsectionItem &&
              subsectionItem.children &&
              subsectionItem.source === "example"
            ) {
              const keyId = `${sectionName}/${subsectionName}`;
              if (!createdKeys.has(keyId)) {
                toCreate.push([sectionName, subsectionName]);
                createdKeys.add(keyId);
              }
            }
          }
        }
      }

      // Stage subsection creation and field edits together. One Save Config
      // action uses one update request, regardless of the number of fields.
      const updates = [
        ...toCreate.map((path) => ({ path, value: "{}" })),
        ...pending.map(({ path, value, removeKey }) => {
          // A pending edit must not put an old client name back after rename.
          if (path[0] === "TRACKERS" && path[2] === "client_to_skip") {
            for (const [oldName, newName] of pendingRenamedTorrentClients) {
              value = replaceClientNameInValue(value, oldName, newName);
            }
          }
          return { path, value, remove: Boolean(removeKey) };
        }),
      ];
      if (routingPending) {
        // Activate a policy only with the client endpoints and paths it uses.
        await routing.save(updates, clients);
        routingPending = false;
        if (pendingChangeCount === 1) {
          setStatusWithClear("Saved", "success", 1500);
          return;
        }
      } else {
        await window.UAConfigSave.saveUpdates(
          apiFetch,
          API_BASE,
          updates,
          clients,
        );
      }

      // Never replay a successful batch if a subsequent removal fails.
      committed = Boolean(
        routing.dirty || updates.length || clients.operation_id,
      );
      setPendingChanges(new Map());
      setPendingRenamedTorrentClients(new Map());
      setPendingTorrentClients(new Map());
      overrideDrafts.current.clear();
      for (const clientName of pendingRemovedTorrentClients) {
        const response = await apiFetch(
          `${API_BASE}/config_remove_subsection`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              path: ["TORRENT_CLIENTS", clientName],
            }),
          },
        );
        const data = await window.UAConfigSave.readResponse(response);
        if (!response.ok || !data.success) {
          throw new Error(data.error || "Failed to remove torrent client");
        }
        committed = true;
        remaining.TORRENT_CLIENTS.delete(clientName);
        setPendingRemovedTorrentClients(new Set(remaining.TORRENT_CLIENTS));
      }
      for (const trackerName of pendingRemovedTrackers) {
        const response = await apiFetch(
          `${API_BASE}/config_remove_subsection`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              path: ["TRACKERS", trackerName],
            }),
          },
        );
        const data = await window.UAConfigSave.readResponse(response);
        if (!response.ok || !data.success) {
          throw new Error(
            data.error || "Failed to remove tracker configuration",
          );
        }
        committed = true;
        remaining.TRACKERS.delete(trackerName);
        setPendingRemovedTrackers(new Set(remaining.TRACKERS));
      }
      setStatusWithClear("Saved", "success", 1500);
      await loadConfigOptions();
    } catch (error) {
      if (committed) await loadConfigOptions(false, remaining);
      setStatusWithClear(error.message || "Failed to save", "error");
    } finally {
      if (clientsMayChange) routing.invalidate(routingPending);
      setIsSaving(false);
    }
  };

  useEffect(() => {
    (async () => {
      await loadCsrfToken();
      await loadConfigOptions();
    })();
  }, []);

  useEffect(() => {
    window.setUAThemeMode(isDarkMode);
  }, [isDarkMode]);

  useEffect(() => {
    const handleStorage = (event) => {
      if (event.key === THEME_KEY) {
        setIsDarkMode(event.newValue === "dark");
      }
    };
    window.addEventListener("storage", handleStorage);
    return () => window.removeEventListener("storage", handleStorage);
  }, []);

  const allImageHosts = useMemo(() => {
    const collectFromItems = (items) => {
      for (const item of items || []) {
        if (item.children && item.children.length) {
          const found = collectFromItems(item.children);
          if (found.length) {
            return found;
          }
        }
        if (item.key && item.key.startsWith("img_host_") && item.help) {
          const helpLine = item.help.find((line) =>
            line.toLowerCase().includes("available image hosts"),
          );
          if (helpLine) {
            const parts = helpLine.split(":");
            if (parts.length >= 2) {
              return parts[1]
                .split(",")
                .map((host) => host.trim().toLowerCase())
                .filter(Boolean);
            }
          }
        }
      }
      return [];
    };

    for (const section of sections) {
      const found = collectFromItems(section.items || []);
      if (found.length) {
        return found;
      }
    }
    return [];
  }, [sections]);

  const usedImageHosts = useMemo(() => {
    const selections = new Map();
    const collectFromItems = (items) => {
      for (const item of items || []) {
        if (item.children && item.children.length) {
          collectFromItems(item.children);
        }
        if (item.key && item.key.startsWith("img_host_")) {
          selections.set(
            item.key,
            String(item.value || "")
              .trim()
              .toLowerCase(),
          );
        }
      }
    };

    for (const section of sections) {
      collectFromItems(section.items || []);
    }
    for (const update of pendingChanges.values()) {
      const fieldKey = String(update.path?.[update.path.length - 1] || "");
      if (fieldKey.startsWith("img_host_")) {
        selections.set(
          fieldKey,
          String(update.value || "")
            .trim()
            .toLowerCase(),
        );
      }
    }
    return new Set(Array.from(selections.values()).filter(Boolean));
  }, [sections, pendingChanges]);

  const activeSection = sections.find(
    (section) => section.section.toLowerCase() === activeTab,
  );
  const descriptionImagesSection = sections.find(
    (section) => section.section === "IMAGES",
  );
  const clientSelectionItem = sections
    .find((section) => section.section === "DEFAULT")
    ?.items?.find(
      (item) =>
        item.subsection === true &&
        normalizeConfigHeading(item.key) === "CLIENT SELECTION",
    );
  const activeDefaultGroup =
    activeSection?.section === "DEFAULT"
      ? getDefaultNavigationGroups(activeSection).find(
          (group) => group.id === activeSubTab,
        )
      : null;
  const activeTrackerGroup =
    activeSection?.section === "TRACKERS"
      ? TRACKER_NAVIGATION_GROUPS.find((group) => group.id === activeSubTab)
      : null;
  const activeTitle =
    activeTab === "security"
      ? "Security"
      : activeTab === "access-log"
        ? "Access Log"
        : activeDefaultGroup?.label ||
          activeTrackerGroup?.label ||
          getConfigSectionLabel(activeSection?.section || "Configuration");
  const activeSubtitle =
    activeSection?.section === "DEFAULT"
      ? "General settings arranged in the order they are used."
      : activeTab === "security"
        ? "Manage WebUI authentication and access controls."
        : activeTab === "access-log"
          ? "Review and configure WebUI access logging."
          : activeSection
            ? "Manage settings for " +
              getConfigSectionLabel(activeSection.section).toLowerCase() +
              "."
            : "Manage Upload Assistant settings.";
  const groupedVisibleItems =
    activeSection?.section === "DEFAULT" && activeSubTab
      ? activeSection.items.filter(
          (item) => getDefaultItemGroupId(item) === activeSubTab,
        )
      : activeSection?.items || [];
  const visibleItems =
    activeSection?.section === "DEFAULT" && activeSubTab === "upload"
      ? prepareUploadWorkflowItems(groupedVisibleItems)
      : groupedVisibleItems;

  const statusClass = "ua-config-status text-sm";
  const pendingArrInstanceIds = new Set();
  let pendingFieldChangeCount = 0;
  for (const update of pendingChanges.values()) {
    const path = Array.isArray(update.path) ? update.path : [];
    const match =
      path[0] === "DEFAULT" && path.length === 2
        ? String(path[1]).match(/^(sonarr|radarr)_(?:url|api_key)_([1-3])$/)
        : null;
    if (match) {
      pendingArrInstanceIds.add(`${match[1]}:${match[2]}`);
    } else {
      pendingFieldChangeCount += 1;
    }
  }
  const pendingChangeCount =
    Number(routing.dirty) +
    pendingFieldChangeCount +
    pendingArrInstanceIds.size +
    pendingTorrentClients.size +
    pendingRenamedTorrentClients.size +
    pendingRemovedTorrentClients.size +
    pendingRemovedTrackers.size;
  const pendingChangeSummaries = useMemo(() => {
    const summaries = [];
    if (routing.dirty) {
      summaries.push({
        id: "routing",
        kind: "routing",
        title: "Automatic torrent routing",
        detail: "Updated routing settings",
      });
    }
    const availableTrackerNames = new Set(
      (trackerCatalog?.trackers || [])
        .filter((tracker) => !tracker.configured)
        .map((tracker) => String(tracker.name || "").toUpperCase())
        .filter(Boolean),
    );
    const availableTrackerChanges = new Map();
    const arrInstanceChanges = new Map();
    const describeValue = (update) => {
      const path = Array.isArray(update.path) ? update.path : [];
      const key = String(path[path.length - 1] || "");
      const parentPath = path.slice(0, -1);
      if (
        path[0] === "TRACKERS" &&
        trackerDefaultOverrideKeys.has(key) &&
        (update.removeKey || update.value === null)
      ) {
        return "Inherit from DEFAULT";
      }
      if (
        key === "tag_overrides" &&
        ((path[0] === "DEFAULT" && path.length === 2) ||
          (path[0] === "TRACKERS" && path.length === 3))
      ) {
        const originalGroups = parseReleaseGroupOverrides(update.originalValue);
        const nextGroups = parseReleaseGroupOverrides(update.value);
        if (!originalGroups || !nextGroups)
          return "Release group overrides changed";
        const added = Object.keys(nextGroups).filter(
          (name) => !Object.prototype.hasOwnProperty.call(originalGroups, name),
        );
        const removed = Object.keys(originalGroups).filter(
          (name) => !Object.prototype.hasOwnProperty.call(nextGroups, name),
        );
        const updated = Object.keys(nextGroups).filter(
          (name) =>
            Object.prototype.hasOwnProperty.call(originalGroups, name) &&
            serializeReleaseGroupOverrides({ [name]: originalGroups[name] }) !==
              serializeReleaseGroupOverrides({ [name]: nextGroups[name] }),
        );
        return (
          [
            ["Added", added],
            ["Removed", removed],
            ["Updated", updated],
          ]
            .filter(([, names]) => names.length)
            .map(
              ([action, names]) =>
                `${action} ${names.length === 1 ? "group" : "groups"} ${names.join(", ")}`,
            )
            .join("; ") || "Release group overrides changed"
        );
      }
      if (path[0] === "TRACKERS" && key === "default_trackers") {
        const normalizeTrackers = (value) =>
          String(value || "")
            .split(",")
            .map((tracker) => tracker.trim().toUpperCase())
            .filter(Boolean);
        const originalTrackers = normalizeTrackers(update.originalValue);
        const nextTrackers = normalizeTrackers(update.value);
        const originalSet = new Set(originalTrackers);
        const nextSet = new Set(nextTrackers);
        const added = nextTrackers.filter(
          (tracker) => !originalSet.has(tracker),
        );
        const removed = originalTrackers.filter(
          (tracker) => !nextSet.has(tracker),
        );
        const descriptions = [];
        if (added.length) {
          descriptions.push(
            `Added ${added.map(getTrackerDisplayName).join(", ")}`,
          );
        }
        if (removed.length) {
          descriptions.push(
            `Removed ${removed.map(getTrackerDisplayName).join(", ")}`,
          );
        }
        return descriptions.join("; ") || "Default tracker order changed";
      }
      if (path[0] === "DEFAULT" && key === "personal_release_groups") {
        const normalizeReleaseGroups = (value) => {
          let parsedValue = value;
          if (typeof parsedValue === "string") {
            try {
              parsedValue = JSON.parse(parsedValue);
            } catch (error) {
              parsedValue = parsedValue.split(/[\s,]+/);
            }
          }
          return (Array.isArray(parsedValue) ? parsedValue : [])
            .map((group) => String(group ?? "").trim())
            .filter(Boolean);
        };
        const originalGroups = normalizeReleaseGroups(update.originalValue);
        const nextGroups = normalizeReleaseGroups(update.value);
        const originalSet = new Set(
          originalGroups.map((group) => group.toLowerCase()),
        );
        const nextSet = new Set(nextGroups.map((group) => group.toLowerCase()));
        const added = nextGroups.filter(
          (group) => !originalSet.has(group.toLowerCase()),
        );
        const removed = originalGroups.filter(
          (group) => !nextSet.has(group.toLowerCase()),
        );
        const descriptions = [];
        if (added.length) descriptions.push(`Added ${added.join(", ")}`);
        if (removed.length) descriptions.push(`Removed ${removed.join(", ")}`);
        return descriptions.join("; ") || "Personal release groups changed";
      }
      if (
        path[0] === "DEFAULT" &&
        ["injecting_client_list", "searching_client_list"].includes(key)
      ) {
        const normalizeClients = (value) => {
          let parsedValue = value;
          if (typeof parsedValue === "string") {
            try {
              parsedValue = JSON.parse(parsedValue);
            } catch (error) {
              parsedValue = parsedValue.split(",");
            }
          }
          return (Array.isArray(parsedValue) ? parsedValue : [])
            .map((client) => String(client ?? "").trim())
            .filter(Boolean);
        };
        const originalClients = normalizeClients(update.originalValue);
        const nextClients = normalizeClients(update.value);
        const originalSet = new Set(
          originalClients.map((client) => client.toLowerCase()),
        );
        const nextSet = new Set(
          nextClients.map((client) => client.toLowerCase()),
        );
        const added = nextClients.filter(
          (client) => !originalSet.has(client.toLowerCase()),
        );
        const removed = originalClients.filter(
          (client) => !nextSet.has(client.toLowerCase()),
        );
        const descriptions = [];
        if (added.length) descriptions.push(`Added ${added.join(", ")}`);
        if (removed.length) descriptions.push(`Removed ${removed.join(", ")}`);
        return descriptions.join("; ") || "Client selection changed";
      }
      if (path[0] === "TORRENT_CLIENTS" && key === "super_seed_trackers") {
        const normalizeSuperSeedTrackers = (value) => {
          let parsedValue = value;
          if (typeof parsedValue === "string") {
            try {
              parsedValue = JSON.parse(parsedValue);
            } catch (error) {
              parsedValue = parsedValue.split(/[\s,]+/);
            }
          }
          return (Array.isArray(parsedValue) ? parsedValue : [])
            .map((tracker) =>
              String(tracker ?? "")
                .trim()
                .toUpperCase(),
            )
            .filter(Boolean);
        };
        const originalTrackers = normalizeSuperSeedTrackers(
          update.originalValue,
        );
        const nextTrackers = normalizeSuperSeedTrackers(update.value);
        const originalSet = new Set(originalTrackers);
        const nextSet = new Set(nextTrackers);
        const added = nextTrackers.filter(
          (tracker) => !originalSet.has(tracker),
        );
        const removed = originalTrackers.filter(
          (tracker) => !nextSet.has(tracker),
        );
        const descriptions = [];
        if (added.length) descriptions.push(`Added ${added.join(", ")}`);
        if (removed.length) descriptions.push(`Removed ${removed.join(", ")}`);
        return descriptions.join("; ") || "Super-seed trackers changed";
      }
      if (
        isSensitiveKeyForPath(key, parentPath) ||
        /(cookie|token|secret|passkey)/i.test(key)
      ) {
        return "Sensitive value changed";
      }
      if (path[0] === "DEFAULT" && key === "logo_language") {
        const selectedLanguage = LOGO_LANGUAGE_OPTIONS.find(
          (option) => option.value === update.value,
        );
        if (selectedLanguage) return `Set to ${selectedLanguage.label}`;
      }
      if (update.value === "" || update.value === null) return "Set to empty";
      if (
        path[0] === "DEFAULT" &&
        path.length === 2 &&
        ["overlay_position", "overlay_layout"].includes(key)
      ) {
        const selectedChoice = SCREENSHOT_OVERLAY_CHOICES[key].find(
          ([value]) => value === update.value,
        );
        if (selectedChoice) return `Set to ${selectedChoice[1]}`;
      }
      if (key === "tracker_description_mode") {
        const selectedMode = TRACKER_DESCRIPTION_MODE_OPTIONS.find(
          (option) => option.value === String(update.value),
        );
        if (selectedMode) return `Set to ${selectedMode.label}`;
      }
      if (typeof update.value === "boolean") {
        return `Set to ${update.value ? "True" : "False"}`;
      }
      let displayValue;
      if (typeof update.value === "string") {
        displayValue = update.value;
      } else {
        try {
          displayValue = JSON.stringify(update.value);
        } catch (error) {
          displayValue = "Structured value changed";
        }
      }
      if (displayValue === undefined) return "Value changed";
      const conciseValue = String(displayValue);
      return `Set to ${
        conciseValue.length > 72
          ? conciseValue.slice(0, 69) + "…"
          : conciseValue
      }`;
    };
    const describePath = (update) => {
      const path = Array.isArray(update.path) ? update.path : [];
      return path
        .map((part, index) => {
          const value = String(part);
          if (index === 0) {
            if (value.toUpperCase() === "DEFAULT") return "Main Settings";
            return getConfigSectionLabel(value);
          }
          if (index === 1 && path[0] === "TORRENT_CLIENTS") {
            return value;
          }
          if (index === 1 && path[0] === "TRACKERS") {
            if (value === "default_trackers") return "Default Trackers";
            return getTrackerDisplayName(value);
          }
          return formatConfigFieldLabel(value, path.slice(0, index));
        })
        .join(" › ");
    };

    for (const [pathKey, update] of pendingChanges) {
      const path = Array.isArray(update.path) ? update.path : [];
      const arrFieldMatch =
        path[0] === "DEFAULT" && path.length === 2
          ? String(path[1]).match(/^(sonarr|radarr)_(?:url|api_key)_([1-3])$/)
          : null;
      if (arrFieldMatch) {
        const service = arrFieldMatch[1];
        const instanceIndex = Number(arrFieldMatch[2]);
        const instanceKey = `${service}:${instanceIndex}`;
        const instanceChanges = arrInstanceChanges.get(instanceKey) || {
          service,
          instanceIndex,
          pathKeys: [],
          updates: [],
        };
        instanceChanges.pathKeys.push(pathKey);
        instanceChanges.updates.push(update);
        arrInstanceChanges.set(instanceKey, instanceChanges);
        continue;
      }
      const trackerName = String(path[1] || "").toUpperCase();
      const isAvailableTrackerChange =
        path[0] === "TRACKERS" &&
        path.length > 2 &&
        availableTrackerNames.has(trackerName);
      if (isAvailableTrackerChange) {
        const trackerChanges = availableTrackerChanges.get(trackerName) || [];
        trackerChanges.push(pathKey);
        availableTrackerChanges.set(trackerName, trackerChanges);
        continue;
      }
      summaries.push({
        id: `field:${pathKey}`,
        kind: "field",
        pathKey,
        title: describePath(update) || "Configuration value",
        detail: describeValue(update),
      });
    }
    for (const instanceChanges of arrInstanceChanges.values()) {
      const originalConfigured = instanceChanges.updates.some(
        (update) =>
          update.originalValue !== null &&
          update.originalValue !== undefined &&
          String(update.originalValue).trim() !== "",
      );
      const nextConfigured = instanceChanges.updates.some(
        (update) =>
          update.value !== null &&
          update.value !== undefined &&
          String(update.value).trim() !== "",
      );
      const serviceLabel =
        instanceChanges.service === "sonarr" ? "Sonarr" : "Radarr";
      const instanceLabel = `${serviceLabel} Instance ${instanceChanges.instanceIndex + 1}`;
      let detail = `Updated ${instanceLabel}`;
      if (!originalConfigured && nextConfigured) {
        detail = `Added ${instanceLabel}`;
      }
      if (originalConfigured && !nextConfigured) {
        detail = `Removed ${instanceLabel}`;
      }
      summaries.push({
        id: `arr-instance:${instanceChanges.service}:${instanceChanges.instanceIndex}`,
        kind: "arr-instance",
        pathKeys: instanceChanges.pathKeys,
        title: `${serviceLabel} › Instance ${instanceChanges.instanceIndex + 1}`,
        detail,
      });
    }
    for (const [trackerName, pathKeys] of availableTrackerChanges) {
      const settingCount = pathKeys.length;
      const detailParts = [
        `${settingCount} setting${settingCount === 1 ? "" : "s"} changed`,
      ];
      const groupUpdate = pathKeys
        .map((pathKey) => pendingChanges.get(pathKey))
        .find((update) => update.path[2] === "tag_overrides");
      if (groupUpdate) detailParts.push(describeValue(groupUpdate));
      summaries.push({
        id: `available-tracker:${trackerName}`,
        kind: "available-tracker",
        trackerName,
        pathKeys,
        title: `Configure tracker › ${getTrackerDisplayName(trackerName)}`,
        detail: detailParts.join("; "),
      });
    }
    for (const [clientName, templateName] of pendingTorrentClients) {
      const templateLabel =
        TORRENT_CLIENT_TEMPLATE_LABELS[
          String(templateName || "").toLowerCase()
        ] || formatDisplayLabel(templateName);
      summaries.push({
        id: `client-add:${clientName}`,
        kind: "client-add",
        clientName,
        title: "Add torrent client",
        detail: `${clientName} · ${templateLabel}`,
      });
    }
    for (const [oldName, newName] of pendingRenamedTorrentClients) {
      summaries.push({
        id: `client-rename:${oldName}`,
        kind: "client-rename",
        originalName: oldName,
        currentName: newName,
        title: "Rename torrent client",
        detail: `${oldName} → ${newName}`,
      });
    }
    for (const clientName of pendingRemovedTorrentClients) {
      summaries.push({
        id: `client-remove:${clientName}`,
        kind: "client-remove",
        clientName,
        title: "Remove torrent client",
        detail: clientName,
      });
    }
    for (const trackerName of pendingRemovedTrackers) {
      summaries.push({
        id: `tracker-remove:${trackerName}`,
        kind: "tracker-remove",
        trackerName,
        title: "Remove tracker configuration",
        detail: getTrackerDisplayName(String(trackerName)),
      });
    }
    return summaries;
  }, [
    pendingChanges,
    pendingRemovedTorrentClients,
    pendingRemovedTrackers,
    pendingRenamedTorrentClients,
    pendingTorrentClients,
    routing.dirty,
    trackerCatalog,
  ]);
  useEffect(() => {
    if (pendingChangeCount === 0) {
      setIsPendingSummaryOpen(false);
    }
  }, [pendingChangeCount]);
  const discardPendingSummary = (summary) => {
    if (summary.kind === "routing") {
      routing.discard();
    } else if (summary.kind === "field") {
      setPendingChanges((currentChanges) => {
        const next = new Map(currentChanges);
        next.delete(summary.pathKey);
        return next;
      });
      window.dispatchEvent(
        new CustomEvent(CONFIG_FIELD_RESET_EVENT, {
          detail: { pathKey: summary.pathKey },
        }),
      );
    } else if (summary.kind === "arr-instance") {
      setPendingChanges((currentChanges) => {
        const next = new Map(currentChanges);
        summary.pathKeys.forEach((pathKey) => next.delete(pathKey));
        return next;
      });
      summary.pathKeys.forEach((pathKey) => {
        window.dispatchEvent(
          new CustomEvent(CONFIG_FIELD_RESET_EVENT, {
            detail: { pathKey },
          }),
        );
      });
    } else if (summary.kind === "available-tracker") {
      setPendingChanges((currentChanges) => {
        const next = new Map(currentChanges);
        summary.pathKeys.forEach((pathKey) => next.delete(pathKey));
        return next;
      });
      summary.pathKeys.forEach((pathKey) => {
        window.dispatchEvent(
          new CustomEvent(CONFIG_FIELD_RESET_EVENT, {
            detail: { pathKey },
          }),
        );
      });
    } else if (summary.kind === "client-add") {
      removePendingTorrentClient(summary.clientName);
    } else if (summary.kind === "client-rename") {
      undoRenameTorrentClient(summary.originalName, summary.currentName);
    } else if (summary.kind === "client-remove") {
      undoRemoveTorrentClient(summary.clientName);
    } else if (summary.kind === "tracker-remove") {
      undoRemoveTracker(summary.trackerName);
    }
  };
  const saveDisabled = isSaving || routing.busy || pendingChangeCount === 0;
  const isAdministrationTab =
    activeTab === "security" || activeTab === "access-log";
  const saveButtonClass =
    "ua-config-save-button rounded-lg px-4 py-2 text-sm font-semibold" +
    (saveDisabled ? " cursor-not-allowed opacity-50" : "");
  const statusTypeClass = statusClassFor(status.type, isDarkMode);

  const browseForFolder = (fieldLabel) =>
    new Promise((resolve) => {
      if (folderPickerResolveRef.current) {
        folderPickerResolveRef.current(null);
      }
      folderPickerResolveRef.current = resolve;
      setFolderPicker({ fieldLabel });
    });

  const finishFolderPicker = (selectedPath) => {
    const resolve = folderPickerResolveRef.current;
    folderPickerResolveRef.current = null;
    setFolderPicker(null);
    if (resolve) resolve(selectedPath || null);
  };

  const finishSettingsReauth = (confirmed) => {
    const pending = settingsReauthRef.current;
    settingsReauthRef.current = null;
    setSettingsReauth(null);
    if (pending) pending.resolve(confirmed);
  };

  const handleLogout = async () => {
    try {
      const resp = await apiFetch("/logout", { method: "POST" });
      if (resp && resp.redirected) {
        window.location = resp.url;
      } else {
        window.location = "/login";
      }
    } catch (err) {
      // Fallback to hard redirect
      window.location = "/login";
    }
  };

  const configPage = (
    <div
      className={
        "ua-config-page min-h-screen " +
        (isDarkMode ? "ua-mode-dark" : "ua-mode-light")
      }
    >
      {settingsReauth && (
        <SettingsReauthModal
          totpRequired={settingsReauth.totpRequired}
          onCancel={() => finishSettingsReauth(false)}
          onConfirmed={() => finishSettingsReauth(true)}
        />
      )}
      {folderPicker && (
        <FolderPickerModal
          fieldLabel={folderPicker.fieldLabel}
          onCancel={() => finishFolderPicker(null)}
          onSelect={finishFolderPicker}
        />
      )}
      {isHelpResourcesOpen && (
        <HelpResourcesModal
          updateStatus={updateStatus}
          isCheckingForUpdates={isCheckingForUpdates}
          onCheckForUpdates={checkForUpdatesNow}
          onOpenChangelog={openChangelog}
          onClose={() => setIsHelpResourcesOpen(false)}
        />
      )}
      {isChangelogOpen && (
        <window.UAChangelogModal onClose={() => setIsChangelogOpen(false)} />
      )}
      {isUpdateStatusOpen && visibleUpdateStatus && (
        <window.UAUpdateStatusModal
          status={visibleUpdateStatus}
          onClose={() => setIsUpdateStatusOpen(false)}
          onDismiss={dismissCurrentUpdate}
          onOpenChangelog={openChangelog}
        />
      )}
      {renameClientSource && (
        <RenameTorrentClientModal
          sourceName={renameClientSource}
          existingNames={torrentClients}
          onCancel={() => setRenameClientSource("")}
          onRename={(newName) =>
            renameTorrentClient(renameClientSource, newName)
          }
        />
      )}
      {isMobileLayout && isMobileNavOpen && (
        <button
          type="button"
          className="ua-config-drawer-overlay fixed inset-0 z-40"
          aria-label="Close configuration navigation"
          onClick={() => setIsMobileNavOpen(false)}
        ></button>
      )}

      <div className="min-h-screen">
        <ConfigApplicationRail
          trackers={trackerCatalog.trackers}
          onOpenTracker={openTrackerSettings}
          isMobileLayout={isMobileLayout}
          colorTheme={colorTheme}
          onColorThemeChange={handleColorThemeChange}
          interfaceStyle={interfaceStyle}
          onInterfaceStyleChange={handleInterfaceStyleChange}
          isDarkMode={isDarkMode}
          onToggleMode={() => setIsDarkMode((prev) => !prev)}
          updateStatus={visibleUpdateStatus}
          onOpenUpdate={() =>
            visibleUpdateStatus ? setIsUpdateStatusOpen(true) : openChangelog()
          }
          onOpenHelp={() => setIsHelpResourcesOpen(true)}
          onLogout={handleLogout}
        />

        <aside
          id="config-sidebar"
          className={
            "ua-config-sidebar fixed inset-y-0 transform transition-transform duration-200 " +
            (isMobileLayout
              ? `left-0 z-50 w-72 ${isMobileNavOpen ? "translate-x-0" : "-translate-x-full"}`
              : "left-20 z-20 w-64 translate-x-0")
          }
          style={{ touchAction: "pan-y" }}
          onClickCapture={suppressClickAfterMobileNavSwipe}
          onPointerDown={startMobileNavGesture}
          onPointerMove={moveMobileNavGesture}
          onPointerUp={finishMobileNavGesture}
          onPointerCancel={cancelMobileNavGesture}
        >
          <ConfigSidebar
            trackers={trackerCatalog.trackers}
            searchEntries={searchEntries}
            onOpenSearchResult={openSearchResult}
            onOpenTracker={openTrackerSettings}
            isMobileLayout={isMobileLayout}
            sections={sections}
            activeTab={activeTab}
            activeSubTab={activeSubTab}
            onNavigate={navigateTo}
            onClose={() => setIsMobileNavOpen(false)}
            colorTheme={colorTheme}
            onColorThemeChange={handleColorThemeChange}
            interfaceStyle={interfaceStyle}
            onInterfaceStyleChange={handleInterfaceStyleChange}
            isDarkMode={isDarkMode}
            onToggleMode={() => setIsDarkMode((prev) => !prev)}
            updateStatus={visibleUpdateStatus}
            onOpenUpdate={() => {
              if (visibleUpdateStatus) setIsUpdateStatusOpen(true);
              else openChangelog();
              setIsMobileNavOpen(false);
            }}
            onOpenHelp={() => {
              setIsHelpResourcesOpen(true);
              setIsMobileNavOpen(false);
            }}
            onLogout={handleLogout}
          />
        </aside>

        <div className={`min-w-0 ${isMobileLayout ? "" : "ml-[21rem]"}`}>
          <header className="ua-config-header sticky top-0 z-30 h-20 border-b">
            <div className="flex h-full items-center justify-between gap-4 px-4 py-3 sm:px-6 lg:px-8">
              <div className="flex min-w-0 items-center gap-3">
                {isMobileLayout && (
                  <button
                    type="button"
                    className="ua-config-icon-button shrink-0"
                    aria-label="Open configuration navigation"
                    aria-controls="config-sidebar"
                    aria-expanded={isMobileNavOpen}
                    onClick={() => setIsMobileNavOpen(true)}
                  >
                    <span aria-hidden="true">☰</span>
                  </button>
                )}
                <div className="min-w-0">
                  <h1 className="ua-config-page-title truncate text-lg font-bold sm:text-xl">
                    {activeTitle}
                  </h1>
                  <p className="ua-config-page-subtitle mt-0.5 hidden truncate text-sm sm:block">
                    {activeSubtitle}
                  </p>
                </div>
              </div>

              <div className="flex shrink-0 items-center gap-3">
                {status.text && sections.length > 0 && (
                  <span
                    className={
                      statusClass + " " + statusTypeClass + " hidden lg:inline"
                    }
                    role="status"
                  >
                    {status.text}
                  </span>
                )}
                {pendingChangeCount > 0 && (
                  <div className="relative" ref={pendingSummaryRef}>
                    <button
                      type="button"
                      className="ua-config-pending-trigger rounded-lg px-3 py-2 text-sm font-semibold"
                      onClick={() =>
                        setIsPendingSummaryOpen((isOpen) => !isOpen)
                      }
                      aria-expanded={isPendingSummaryOpen}
                      aria-controls="pending-change-summary"
                      title={`${pendingChangeCount} unsaved ${
                        pendingChangeCount === 1 ? "change" : "changes"
                      }`}
                    >
                      <span className="hidden lg:inline">
                        {pendingChangeCount} unsaved{" "}
                        {pendingChangeCount === 1 ? "change" : "changes"}
                      </span>
                      <span className="lg:hidden">{pendingChangeCount}</span>
                    </button>
                    {isPendingSummaryOpen && (
                      <div
                        id="pending-change-summary"
                        className="ua-config-pending-popover absolute right-0 top-full z-50 mt-2 w-[min(24rem,calc(100vw-2rem))] overflow-hidden rounded-xl border shadow-2xl"
                      >
                        <div className="ua-config-pending-popover-header flex items-start justify-between gap-4 border-b px-4 py-3">
                          <div>
                            <h2 className="text-sm font-bold">
                              Pending changes
                            </h2>
                            <p className="mt-0.5 text-xs">
                              These changes have not been saved.
                            </p>
                          </div>
                          <button
                            type="button"
                            className="ua-config-pending-close rounded-md px-2 py-1 text-sm"
                            onClick={() => setIsPendingSummaryOpen(false)}
                            aria-label="Close pending changes"
                          >
                            <LucideIcon name="x" className="h-4 w-4" />
                          </button>
                        </div>
                        <div className="max-h-80 space-y-2 overflow-y-auto p-2">
                          {pendingChangeSummaries.map((summary) => (
                            <div
                              className="ua-config-pending-item flex items-center gap-3 rounded-lg border px-3 py-2"
                              key={summary.id}
                            >
                              <div className="min-w-0 flex-1">
                                <div className="break-words text-sm font-semibold">
                                  {summary.title}
                                </div>
                                <div className="ua-config-pending-item-detail mt-0.5 break-words text-xs">
                                  {summary.detail}
                                </div>
                              </div>
                              <button
                                type="button"
                                className="ua-config-pending-item-discard shrink-0 rounded-md border px-2.5 py-1.5 text-xs font-semibold"
                                disabled={isSaving || routing.busy}
                                onClick={() => discardPendingSummary(summary)}
                                aria-label={`Discard change: ${summary.title}`}
                              >
                                Discard
                              </button>
                            </div>
                          ))}
                        </div>
                        <div className="ua-config-pending-popover-footer border-t p-3">
                          <button
                            type="button"
                            className="ua-config-discard-button w-full rounded-lg border px-3 py-2 text-sm font-semibold"
                            onClick={discardAllChanges}
                            disabled={isSaving || routing.busy}
                          >
                            Discard all changes
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                )}
                {!isAdministrationTab && (
                  <button
                    type="button"
                    className={saveButtonClass}
                    onClick={saveAllChanges}
                    disabled={saveDisabled}
                  >
                    {isSaving ? "Saving..." : "Save Config"}
                  </button>
                )}
              </div>
            </div>
          </header>

          <main className="ua-config-main px-4 py-5 sm:px-6 sm:py-6 lg:px-8">
            <div className="w-full">
              {/* Always show loading/error area until content loads - prevents an empty screen on first run. */}
              {sections.length === 0 && (
                <div className="ua-config-state-panel flex min-h-48 flex-col items-start justify-center rounded-xl border p-6">
                  {status.text && (
                    <div
                      className={statusClass + " " + statusTypeClass + " mb-3"}
                      role="status"
                    >
                      {status.text}
                    </div>
                  )}
                  {status.type === "error" && (
                    <button
                      type="button"
                      onClick={() => loadConfigOptions(true)}
                      className="ua-config-save-button rounded-lg px-4 py-2 text-sm font-semibold"
                    >
                      Retry
                    </button>
                  )}
                  {status.type === "info" && status.text && (
                    <div className="ua-config-page-subtitle mt-2 text-sm">
                      If this takes too long, check your connection or try
                      refreshing.
                    </div>
                  )}
                </div>
              )}

              {sections.length > 0 && (
                <div className="space-y-5">
                  {/* Config load warning banner */}
                  {configWarning && (
                    <div
                      className="ua-config-warning rounded-xl border px-4 py-3 text-sm"
                      role="alert"
                    >
                      <span className="font-semibold">Warning: </span>
                      {configWarning}
                    </div>
                  )}
                  {status.text && (
                    <div
                      className={
                        "ua-config-inline-status rounded-lg border px-4 py-3 lg:hidden " +
                        statusClass +
                        " " +
                        statusTypeClass
                      }
                      role="status"
                    >
                      {status.text}
                    </div>
                  )}

                  {/* Tab Content */}
                  <div className="space-y-4" inert={isSaving ? "" : undefined}>
                    {activeTab === "security" && (
                      <SecurityTab isDarkMode={isDarkMode} />
                    )}
                    {activeTab === "access-log" && (
                      <AccessLogTab isDarkMode={isDarkMode} />
                    )}
                    {activeSection && (
                      <React.Fragment>
                        <ItemList
                          requestedTracker={requestedTracker}
                          onSavedApiKeyStatus={updateSavedApiKeyStatus}
                          items={visibleItems}
                          pathParts={[activeSection.section]}
                          depth={0}
                          isDarkMode={isDarkMode}
                          allImageHosts={allImageHosts}
                          usedImageHosts={usedImageHosts}
                          fullWidth={true}
                          expandedGroups={expandedGroups}
                          toggleGroup={toggleGroup}
                          torrentClients={torrentClients}
                          clientSelectionItem={clientSelectionItem}
                          routing={routing}
                          isSaving={isSaving}
                          trackerView={
                            activeSection.section === "TRACKERS"
                              ? activeSubTab
                              : ""
                          }
                          trackerCatalog={trackerCatalog}
                          pendingChanges={pendingChanges}
                          onAddTorrentClient={addPendingTorrentClient}
                          onRemovePendingTorrentClient={
                            removePendingTorrentClient
                          }
                          onRenameTorrentClient={setRenameClientSource}
                          onTestTorrentClient={testTorrentClient}
                          onRemoveTorrentClient={removeTorrentClient}
                          onUndoRemoveTorrentClient={undoRemoveTorrentClient}
                          onRemoveTracker={removeTracker}
                          onUndoRemoveTracker={undoRemoveTracker}
                          onRefreshTrackerCatalog={loadTrackerCatalog}
                          clientTestStates={clientTestStates}
                          externalToolStatuses={externalToolStatuses}
                          externalToolStatusError={externalToolStatusError}
                          isCheckingExternalTools={isCheckingExternalTools}
                          onCheckExternalTools={checkExternalTools}
                          onTestProwlarr={testProwlarr}
                          prowlarrTestState={prowlarrTestState}
                          onBrowseFolder={browseForFolder}
                          onValueChange={onValueChange}
                        />
                        {activeSection.section === "DEFAULT" &&
                          activeSubTab === "descriptions" &&
                          descriptionImagesSection && (
                            <DescriptionImagesSection
                              section={descriptionImagesSection}
                              isDarkMode={isDarkMode}
                              allImageHosts={allImageHosts}
                              usedImageHosts={usedImageHosts}
                              torrentClients={torrentClients}
                              onValueChange={onValueChange}
                            />
                          )}
                      </React.Fragment>
                    )}
                  </div>
                </div>
              )}
            </div>
          </main>
        </div>
      </div>
    </div>
  );

  return (
    <OverrideDraftContext.Provider value={overrideDrafts}>
      <TrackerDefaultValuesContext.Provider
        value={Object.fromEntries(
          [...trackerDefaultOverrideKeys, "tag_overrides"].map((key) => [
            key,
            getEffectiveDefaultValue(key),
          ]),
        )}
      >
        <ConfigSearchTargetContext.Provider value={searchTarget}>
          {configPage}
        </ConfigSearchTargetContext.Provider>
      </TrackerDefaultValuesContext.Provider>
    </OverrideDraftContext.Provider>
  );
}

(function mountConfigApp() {
  const rootEl = document.getElementById("page-root");
  if (!rootEl || !window.React || !window.ReactDOM) {
    return;
  }
  const root = ReactDOM.createRoot(rootEl);
  root.render(
    React.createElement(
      ConfigErrorBoundary,
      null,
      React.createElement(ConfigApp),
    ),
  );
})();

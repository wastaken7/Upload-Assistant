// Search the Configuration page by setting name, key, help text and keywords.
// Only names and descriptions are indexed, never the configured values.
(() => {
  // Words users may type interchangeably. Applies to every setting, so prefer a
  // group here over repeating the same keyword for many settings below.
  const SYNONYM_GROUPS = [
    ["screenshot", "screen", "screencap", "capture"],
    ["image", "picture", "photo"],
    ["credential", "login", "authentication", "account"],
    ["password", "passphrase"],
    ["username", "user"],
    ["key", "token", "secret"],
    ["folder", "directory", "dir", "path", "location"],
    ["notification", "alert"],
    ["duplicate", "dupe"],
    ["anonymous", "anon"],
    ["delay", "wait", "interval", "pause", "sleep"],
    ["timeout", "expire", "ttl", "lifetime"],
    ["concurrency", "parallel", "simultaneous", "thread"],
    ["bandwidth", "speed", "throttle"],
    ["log", "logging", "verbose"],
    ["size", "width", "resolution"],
    ["torrent client", "seedbox", "bittorrent"],
    ["tag", "label", "category"],
    ["adult", "xxx", "porn"],
    ["retry", "attempt"],
  ];

  // Terms that appear in neither the setting's name nor its help text.
  // tests/test_webui_config_search.py rejects keys that no longer exist.
  const SETTING_KEYWORDS = {
    add_logo: ["artwork", "banner"],
    algorithm: ["hable", "mobius", "reinhard", "hdr"],
    anon: ["hide username", "privacy"],
    audible_domain: ["audiobook", "region", "country"],
    charLimit: ["description length"],
    check_predb: ["scene"],
    cross_seeding: ["reseed"],
    custom_signature: ["footer", "credits"],
    debug: ["test", "dry run", "troubleshoot"],
    default_torrent_client: ["qbittorrent", "rtorrent", "deluge", "seeding"],
    dupe_size_difference_tolerance: ["threshold", "percentage"],
    embed_links: ["clickable"],
    ffmpeg_compression: ["png", "quality"],
    ffmpeg_limit: ["cpu", "performance"],
    history_enabled: ["past uploads", "privacy"],
    img_host_1: ["imgbb", "ptscreens", "imgbox", "priority", "provider"],
    inject_delay: ["seeding"],
    linking: ["hardlink", "symlink", "reflink"],
    local_path: ["docker", "container", "mount", "volume"],
    logo_language: ["locale", "translation"],
    max_retries: ["failure"],
    metadata_cache_enabled: ["offline", "faster"],
    mkbrr: ["hashing", "piece size", "create torrent"],
    modq: ["moderation"],
    multiScreens: ["season", "episodes"],
    notify_discord_webhook_url: ["chat", "message"],
    notify_telegram_bot_token: ["chat", "message"],
    obscure_subject: ["obfuscate", "privacy"],
    overlay_timestamp: ["time", "watermark"],
    personal_release_groups: ["my group", "own release", "internal"],
    post_upload_hooks: ["script", "command", "automation"],
    prefer_max_16_torrent: ["piece size"],
    process_limit: ["cpu", "memory", "performance"],
    qbit_bandwidth_control: ["slow", "network"],
    sfx_on_prompt: ["mute", "audio", "beep", "notification"],
    skip_auto_torrent: ["reuse", "existing", "hash"],
    stats_enabled: ["analytics", "tracking", "privacy"],
    suppress_warnings: ["hide", "silence"],
    tag_overrides: ["custom group", "per group"],
    tmdb_api: ["themoviedb", "movie database"],
    tone_map: ["hdr", "dolby vision", "washed out", "colors"],
    tvdb_api: ["thetvdb", "series"],
    twitch_client_id: ["igdb", "games"],
    update_notification: ["new version", "upgrade"],
    upload_order: ["sequence", "priority", "usenet first"],
    webui_keep_uploads_on_disconnect: ["background", "browser closed"],
    webui_unattended_prompt_timeout: ["idle", "abandoned"],
    write_log: ["file", "troubleshoot"],
  };

  // Strip accents, punctuation and plural endings.
  const words = (value) =>
    String(value || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .split(/[^\p{L}\p{N}]+/u)
      .filter(Boolean)
      .map((word) =>
        word.length > 3 && /[^s]s$/.test(word) ? word.slice(0, -1) : word,
      );
  const normalize = (value) => words(value).join(" ");
  // Keys only: names such as qBittorrent and 2FA are single words.
  const splitCamelCase = (key) => key.replace(/([a-z])([A-Z])/g, "$1 $2");
  const compact = (value) => words(value).join("");
  const hasPhrase = (text, phrase) => ` ${text} `.includes(` ${phrase} `);

  const synonymGroups = SYNONYM_GROUPS.map((group) => group.map(normalize));

  const synonymsFor = (term, query) => {
    const found = new Set();
    for (const group of synonymGroups) {
      const matches = group.some((member) =>
        member.includes(" ")
          ? hasPhrase(member, term) && hasPhrase(query, member)
          : member === term || (term.length >= 4 && member.startsWith(term)),
      );
      if (matches) group.forEach((member) => found.add(member));
    }
    found.delete(term);
    return [...found];
  };

  const createEntry = ({
    id,
    label,
    key = "",
    breadcrumb = [],
    help = "",
    keywords = [],
    // Repeated for every tracker: match only when the tracker is named too.
    scope = "",
    target,
  }) => ({
    id,
    label,
    key,
    breadcrumb,
    scope: normalize(scope),
    target,
    name: `${normalize(label)} ${normalize(splitCamelCase(key))}`,
    exactNames: [compact(label), compact(key)].filter(Boolean),
    context: normalize(breadcrumb.join(" ")),
    keywords: normalize(
      [...keywords, ...(SETTING_KEYWORDS[key] || [])].join(" "),
    ),
    help: normalize(help),
  });

  const wordScore = (text, term, exact, prefix) => {
    if (hasPhrase(text, term)) return exact;
    return ` ${text}`.includes(` ${term}`) ? prefix : 0;
  };

  // Names first, then keywords, page names, synonyms and finally help text.
  const termScore = (entry, term, synonyms) =>
    Math.max(
      wordScore(entry.name, term, 100, 85),
      term.length >= 3 && entry.name.includes(term) ? 60 : 0,
      wordScore(entry.keywords, term, 55, 50),
      wordScore(entry.context, term, 40, 35),
      synonyms.some((synonym) => hasPhrase(entry.name, synonym)) ? 30 : 0,
      synonyms.some((synonym) => hasPhrase(entry.keywords, synonym)) ? 25 : 0,
      wordScore(entry.help, term, 15, 10),
    );

  const search = (entries, rawQuery) => {
    const terms = words(rawQuery);
    if (!terms.length) return [];
    const query = terms.join(" ");
    const joined = terms.join("");
    const expanded = terms.map((term) => [term, synonymsFor(term, query)]);

    return entries
      .map((entry, index) => {
        if (
          entry.scope &&
          !terms.some((term) => ` ${entry.scope}`.includes(` ${term}`))
        ) {
          return null;
        }
        if (entry.exactNames.includes(joined)) {
          return { entry, index, score: 1000 };
        }
        let score = 0;
        for (const [term, synonyms] of expanded) {
          const best = termScore(entry, term, synonyms);
          if (!best) {
            // "blu ray" and "hdr10 plus" may be written as a single word.
            const isJoinedName =
              joined.length >= 4 &&
              entry.exactNames.some((name) => name.includes(joined));
            return isJoinedName ? { entry, index, score: 60 } : null;
          }
          score += best;
        }
        return { entry, index, score: score / terms.length };
      })
      .filter(Boolean)
      .sort(
        (left, right) => right.score - left.score || left.index - right.index,
      )
      .map(({ entry }) => entry);
  };

  window.UAConfigSearch = { SETTING_KEYWORDS, createEntry, search };
})();

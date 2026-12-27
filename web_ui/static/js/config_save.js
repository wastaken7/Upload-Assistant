// Keep a large configuration save to one field-update request.
(() => {
  const readResponse = async (response) => {
    if (response.status === 429) {
      throw new Error(
        "Too many requests. Pending changes kept; try saving later.",
      );
    }
    try {
      return await response.json();
    } catch {
      throw new Error(
        `Unable to read the save response (HTTP ${response.status}). Your pending changes are still here.`,
      );
    }
  };

  // Pending maps survive an ambiguous response, but are replaced after a
  // successful save or discard. Never persist the draft or its credentials.
  const operationIds = new WeakMap();
  const clientOperations = (renamed, added) => {
    if (!renamed.size && !added.size) return {};
    const draft = renamed.size ? renamed : added;
    if (!operationIds.has(draft)) {
      const bytes = window.crypto.getRandomValues(new Uint8Array(16));
      operationIds.set(
        draft,
        Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(""),
      );
    }
    return {
      operation_id: operationIds.get(draft),
      ...(renamed.size && {
        renames: Array.from(renamed, ([old_name, new_name]) => ({
          old_name,
          new_name,
        })),
      }),
      ...(added.size && {
        additions: Array.from(added, ([name, template]) => ({
          name,
          template,
        })),
      }),
    };
  };

  const saveUpdates = async (apiFetch, apiBase, updates, clients = {}) => {
    if (!updates.length && !clients.operation_id) return;
    const response = await apiFetch(`${apiBase}/config_update`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...clients, ...(updates.length && { updates }) }),
    });
    const data = await readResponse(response);
    if (!response.ok || !data.success) {
      throw new Error(data.error || "Failed to save configuration");
    }
  };

  window.UAConfigSave = { readResponse, saveUpdates, clientOperations };
})();

(() => {
    "use strict";

    const ENTITY_ICONS = {
        films: "◉",
        activities: "▦",
        people: "◍",
        venues: "⌖",
        screenings: "◷",
    };

    const status = {
        schema: null,
        schemaEntities: {},
        data: { entities: {}, filmReview: [] },
        filmReviewById: new Map(),
        entityType: "films",
        selectedId: null,
        draft: null,
        dirty: false,
        saving: false,
        importing: false,
        search: "",
        statusFilter: "all",
        viewMode: "entities",
        issueFilter: "all",
        issueEditing: false,
        issueContext: null,
        sourceCache: new Map(),
        tmdbRecordId: null,
        tmdbQuery: "",
        tmdbYear: "",
        tmdbResults: null,
        tmdbError: "",
        tmdbLoading: false,
        tmdbYearFallback: false,
        toastTimer: null,
    };

    const $ = (id) => document.getElementById(id);

    function clone(value) {
        return JSON.parse(JSON.stringify(value));
    }

    function el(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs || {})) {
            if (value === undefined || value === null || value === false) continue;
            if (key === "class") {
                node.className = value;
            } else if (key === "text") {
                node.textContent = value;
            } else if (key.startsWith("on") && typeof value === "function") {
                node.addEventListener(key.slice(2), value);
            } else if (key === "dataset") {
                Object.assign(node.dataset, value);
            } else if (key === "list" || key === "for" || key === "role") {
                node.setAttribute(key, value);
            } else if (key in node && key !== "list") {
                try {
                    node[key] = value;
                } catch {
                    node.setAttribute(key, value);
                }
            } else {
                node.setAttribute(key, value);
            }
        }
        for (const child of children.flat()) {
            if (child === undefined || child === null || child === false) continue;
            node.append(child instanceof Node ? child : document.createTextNode(String(child)));
        }
        return node;
    }

    function fold(value) {
        return String(value ?? "")
            .normalize("NFD")
            .replace(/[\u0300-\u036f]/g, "")
            .toLowerCase();
    }

    function asArray(value) {
        if (value === null || value === undefined) return [];
        return Array.isArray(value) ? value : [value];
    }

    function candidateUrl(candidate) {
        if (typeof candidate === "string") return candidate;
        if (candidate && typeof candidate === "object") {
            return candidate.url || candidate.src || candidate.imageUrl || candidate.href || "";
        }
        return "";
    }

    function candidateAlt(candidate) {
        return candidate && typeof candidate === "object" ? candidate.alt || "" : "";
    }

    function currentEntity() {
        return status.schemaEntities[status.entityType];
    }

    function currentItems() {
        return status.data.entities[status.entityType] || [];
    }

    function itemId(item) {
        return item.record.candidateId ?? item.record.id;
    }

    function compareItems(a, b) {
        if (a.record.candidateId && b.record.candidateId) {
            return itemTitle(a).localeCompare(itemTitle(b), "es");
        }
        return statusOrder(a.reviewStatus) - statusOrder(b.reviewStatus) || itemTitle(a).localeCompare(itemTitle(b), "es");
    }

    function itemTitle(item) {
        const record = item.record || {};
        if (record.candidateId) {
            const film = findItem("films", asArray(record.filmIds)[0]);
            const activity = findItem("activities", asArray(record.activityIds)[0]);
            const title = record.title || film?.record.title || activity?.record.title || record.candidateId;
            const day = record.date ? `${record.date.slice(8)} ene` : "";
            return [day, record.time, title].filter(Boolean).join(" · ");
        }
        return record.title || record.name || record.id;
    }

    function resetTmdbState(record) {
        status.tmdbRecordId = record ? record.id : null;
        status.tmdbQuery = record ? record.originalTitle || record.title || "" : "";
        status.tmdbYear = record && record.year ? String(record.year) : "";
        status.tmdbResults = null;
        status.tmdbError = "";
        status.tmdbLoading = false;
        status.tmdbYearFallback = false;
    }

    function selectedItem() {
        return currentItems().find((item) => itemId(item) === status.selectedId) || null;
    }

    function findItem(entityType, id) {
        return (status.data.entities[entityType] || []).find((item) => itemId(item) === id) || null;
    }

    function statusLabel(id) {
        const found = status.schema.statuses.find((entry) => entry.id === id);
        return found ? found.label : id;
    }

    function statusOrder(id) {
        if (id === "needs-review") return 0;
        if (id === "autoverified") return 1;
        if (id === "reviewed") return 2;
        return 3;
    }

    function issueExplanation(code) {
        const explanations = status.schema.issueExplanations || {};
        return explanations[code] || "Incidencia personalizada sin explicación predefinida; revisa su código y la fuente original.";
    }

    const MUSOC_IMAGE_HOSTS = new Set(["musocasturies.org", "www.musocasturies.org"]);
    const EXTERNAL_IMAGE_ISSUE = "image-hosted-externally";

    function isExternalImageUrl(value) {
        if (!value) return false;
        try {
            const hostname = new URL(String(value)).hostname.toLowerCase();
            return !MUSOC_IMAGE_HOSTS.has(hostname);
        } catch {
            return true;
        }
    }

    function syncImageHostingIssue() {
        if (!status.draft || !["films", "people"].includes(status.entityType)) return;
        const issues = status.draft.issues || (status.draft.issues = []);
        const external = isExternalImageUrl(status.draft.record.imageUrl);
        const index = issues.indexOf(EXTERNAL_IMAGE_ISSUE);
        if (external && index === -1) {
            issues.push(EXTERNAL_IMAGE_ISSUE);
        } else if (!external && index !== -1) {
            issues.splice(index, 1);
        }
    }

    function totalIssueCount() {
        let total = 0;
        for (const items of Object.values(status.data.entities || {})) {
            for (const item of items) {
                total += new Set(asArray(item.issues)).size;
            }
        }
        return total;
    }

    function issueEntitySummary(group) {
        return status.schema.entities
            .filter((entity) => group.byEntity.has(entity.id))
            .map((entity) => `${group.byEntity.get(entity.id).length} ${entity.label.toLowerCase()}`)
            .join(" · ");
    }

    function itemSubtitle(entityType, item) {
        const record = item.record || {};
        if (entityType === "films") {
            return [record.year, asArray(record.directors).join(", ")].filter(Boolean).join(" · ");
        }
        if (entityType === "activities") {
            return [record.category, record.venue].filter(Boolean).join(" · ");
        }
        if (entityType === "people") {
            return record.role || (record.identityPending ? "Persona por definir" : "");
        }
        if (entityType === "venues") {
            return [record.locality, item.verifiedAddress || item.sourceAddress].filter(Boolean).join(" · ");
        }
        return [record.date, record.time, record.venue, record.locality].filter(Boolean).join(" · ");
    }

    function collectIssueGroups() {
        const query = fold(status.search.trim());
        const groups = new Map();
        for (const entity of status.schema.entities) {
            for (const item of status.data.entities[entity.id] || []) {
                const issues = [...new Set(asArray(item.issues).filter((code) => typeof code === "string" && code))];
                if (!issues.length) continue;
                const haystack = fold([
                    itemTitle(item),
                    itemId(item),
                    JSON.stringify(item.record),
                    ...issues,
                    ...issues.map(issueExplanation),
                ].join(" "));
                if (query && !haystack.includes(query)) continue;
                for (const code of issues) {
                    if (!groups.has(code)) groups.set(code, { code, items: [], byEntity: new Map() });
                    const group = groups.get(code);
                    group.items.push({ entityType: entity.id, item });
                    if (!group.byEntity.has(entity.id)) group.byEntity.set(entity.id, []);
                    group.byEntity.get(entity.id).push(item);
                }
            }
        }
        const result = [...groups.values()];
        for (const group of result) {
            for (const items of group.byEntity.values()) items.sort(compareItems);
        }
        return result.sort((a, b) =>
            b.items.length - a.items.length ||
            issueExplanation(a.code).localeCompare(issueExplanation(b.code), "es") ||
            a.code.localeCompare(b.code),
        );
    }

    function collectIssueGroupItems(code) {
        if (!code) return [];
        const group = collectIssueGroups().find((entry) => entry.code === code);
        if (!group) return [];
        const items = [];
        for (const entity of status.schema.entities) {
            for (const item of group.byEntity.get(entity.id) || []) {
                items.push({ entityType: entity.id, item });
            }
        }
        return items;
    }

    function isIssueEditing() {
        return status.viewMode === "issues" && status.issueEditing;
    }

    function toast(message, isError = false) {
        const node = $("toast");
        node.textContent = message;
        node.className = "toast" + (isError ? " error" : "");
        node.hidden = false;
        window.clearTimeout(status.toastTimer);
        status.toastTimer = window.setTimeout(() => {
            node.hidden = true;
        }, 2800);
    }

    function markDirty() {
        if (!status.dirty) {
            status.dirty = true;
        }
        updateSaveIndicator();
    }

    function updateSaveIndicator() {
        const indicator = $("saveIndicator");
        indicator.className = "topbar-status";
        if (status.importing) {
            indicator.classList.add("saving");
            indicator.textContent = "Importando…";
        } else if (status.saving) {
            indicator.classList.add("saving");
            indicator.textContent = "Guardando…";
        } else if (status.dirty) {
            indicator.classList.add("dirty");
            indicator.textContent = "Cambios sin guardar";
        } else {
            indicator.textContent = "Sin cambios";
        }
        const saveButton = $("saveButton");
        if (saveButton) {
            saveButton.disabled = !status.dirty || status.saving || status.importing;
        }
    }

    function guardUnsaved() {
        if (!status.dirty) return true;
        return window.confirm("Hay cambios sin guardar. ¿Descartarlos?");
    }

    async function refreshData(options = {}) {
        const response = await fetch("/api/data");
        if (!response.ok) throw new Error("No se pudieron cargar los datos");
        status.data = await response.json();
        status.filmReviewById = new Map(
            (status.data.filmReview || []).map((report) => [report.filmId, report]),
        );
        if (!status.schemaEntities[status.entityType]) {
            status.entityType = status.schema.entities[0].id;
        }
        const items = currentItems().slice().sort(compareItems);
        const keep = options.keepSelection
            ? items.find((item) => itemId(item) === status.selectedId)
            : null;
        if (keep) {
            status.selectedId = itemId(keep);
            status.draft = clone(keep);
        } else if (items.length) {
            status.selectedId = itemId(items[0]);
            status.draft = clone(items[0]);
        } else {
            status.selectedId = null;
            status.draft = null;
        }
        status.dirty = false;
        resetTmdbState(status.draft ? status.draft.record : null);
        renderAll();
        updateSaveIndicator();
    }

    async function importFile(file) {
        if (!file) return;
        try {
            if (!guardUnsaved()) return;
            const lower = file.name.toLowerCase();
            const format = lower.endsWith(".json") ? "json" : lower.endsWith(".ods") ? "ods" : null;
            if (!format) {
                toast("Selecciona un archivo .json o .ods", true);
                return;
            }
            if (!window.confirm(`¿Importar "${file.name}"? Se sustituirán todos los datos actuales de la revisión.`)) {
                return;
            }
            status.importing = true;
            updateSaveIndicator();
            try {
                const buffer = await file.arrayBuffer();
                const response = await fetch(`/api/import?format=${format}`, {
                    method: "POST",
                    headers: {
                        "Content-Type": format === "json"
                            ? "application/json"
                            : "application/vnd.oasis.opendocument.spreadsheet",
                        "X-Filename": file.name,
                    },
                    body: buffer,
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(result.error || `Error ${response.status}`);
                }
                await refreshData();
                const counts = result.counts || {};
                const summary = ["films", "activities", "people", "venues", "screenings"]
                    .filter((key) => key in counts)
                    .map((key) => `${counts[key]} ${key}`)
                    .join(" · ");
                const validation = result.validation || {};
                if (validation.errors) {
                    const sample = (validation.sampleErrors || []).slice(0, 5).join("\n");
                    window.alert(
                        `Importación completada con ${validation.errors} errores de validación y ${validation.warnings || 0} avisos.\n` +
                        "Los datos se han cargado igualmente.\n\n" + sample +
                        (validation.errors > 5 ? "\n…" : ""),
                    );
                    toast(`Importado con ${validation.errors} errores de validación`, true);
                } else {
                    toast(`Importado correctamente: ${summary}`);
                }
            } catch (error) {
                toast(`No se pudo importar: ${error.message}`, true);
            } finally {
                status.importing = false;
                updateSaveIndicator();
            }
        } finally {
            $("importInput").value = "";
        }
    }

    function externalLinks() {
        const record = status.draft.record;
        const type = status.entityType;
        const title = itemTitle(status.draft);
        const links = [];
        if (type === "films") {
            const query = [title, record.year].filter(Boolean).join(" ");
            if (record.tmdbUrl) {
                links.push({ label: "TMDB (ficha)", url: record.tmdbUrl });
            }
            const imdbUrl = record.imdbUrl || (record.imdbId ? `https://www.imdb.com/title/${encodeURIComponent(record.imdbId)}/` : "");
            links.push({ label: imdbUrl ? "IMDb (ficha)" : "IMDb", url: imdbUrl || `https://www.imdb.com/find/?q=${encodeURIComponent(title)}&s=tt` });
            links.push({ label: "Google", url: `https://www.google.com/search?q=${encodeURIComponent(query + " película")}` });
            links.push({ label: "YouTube", url: `https://www.youtube.com/results?search_query=${encodeURIComponent(query + " tráiler")}` });
            links.push({ label: "Wikipedia", url: `https://es.wikipedia.org/w/index.php?search=${encodeURIComponent(title)}` });
        } else if (type === "activities") {
            const venue = status.draft.sourceVenueLabel || "";
            links.push({ label: "Google", url: `https://www.google.com/search?q=${encodeURIComponent(title + " MUSOC 2027")}` });
            if (venue) {
                links.push({ label: "Google + sede", url: `https://www.google.com/search?q=${encodeURIComponent(title + " " + venue)}` });
                links.push({ label: "Google Maps", url: `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(venue)}` });
                links.push({ label: "YouTube", url: `https://www.youtube.com/results?search_query=${encodeURIComponent(title + " " + venue)}` });
            }
        } else if (type === "people") {
            const query = [title, record.role].filter(Boolean).join(" ");
            links.push({ label: "Google", url: `https://www.google.com/search?q=${encodeURIComponent(query)}` });
            links.push({ label: "Google Imágenes", url: `https://www.google.com/search?tbm=isch&q=${encodeURIComponent(query)}` });
            links.push({ label: "Wikipedia", url: `https://es.wikipedia.org/w/index.php?search=${encodeURIComponent(title)}` });
        } else if (type === "venues") {
            const address = [
                record.name,
                status.draft.verifiedAddress || status.draft.sourceAddress || "",
                record.locality || "",
            ].filter(Boolean).join(", ");
            links.push({ label: "Google Maps", url: `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(address)}` });
            links.push({ label: "OpenStreetMap", url: `https://www.openstreetmap.org/search?query=${encodeURIComponent(address)}` });
            links.push({ label: "Google", url: `https://www.google.com/search?q=${encodeURIComponent(address + " MUSOC")}` });
        }
        return links;
    }

    function createCopyButton(label, getText) {
        return el("button", {
            class: "btn small ghost",
            type: "button",
            text: label,
            onclick: async () => {
                const text = getText();
                try {
                    if (navigator.clipboard && window.isSecureContext) {
                        await navigator.clipboard.writeText(text);
                    } else {
                        const area = el("textarea", { value: text });
                        area.style.position = "fixed";
                        area.style.opacity = "0";
                        document.body.append(area);
                        area.select();
                        document.execCommand("copy");
                        area.remove();
                    }
                    toast("Copiado al portapapeles");
                } catch {
                    toast("No se pudo copiar", true);
                }
            },
        });
    }

    async function save(options = {}) {
        if (!status.draft || status.saving) return false;
        const id = itemId(status.draft);
        const entity = currentEntity();
        const meta = {};
        for (const field of entity.metaFields || []) {
            meta[field.key] = status.draft[field.key] ?? null;
        }
        const payload = {
            record: status.draft.record,
            reviewStatus: status.draft.reviewStatus,
            issues: status.draft.issues || [],
            meta,
        };
        status.saving = true;
        updateSaveIndicator();
        try {
            const response = await fetch(
                `/api/entities/${encodeURIComponent(status.entityType)}/${encodeURIComponent(id)}`,
                {
                    method: "PUT",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload),
                },
            );
            const result = await response.json().catch(() => ({}));
            if (!response.ok) {
                throw new Error(result.error || `Error ${response.status}`);
            }
            const items = currentItems();
            const index = items.findIndex((item) => itemId(item) === id);
            if (index >= 0) items[index] = result.item;
            status.draft = clone(result.item);
            status.dirty = false;
            renderAll();
            toast(options.message || "Cambios guardados");
            return true;
        } catch (error) {
            status.dirty = true;
            updateSaveIndicator();
            toast(`No se pudo guardar: ${error.message}`, true);
            return false;
        } finally {
            status.saving = false;
            updateSaveIndicator();
        }
    }

    async function markReviewed(options = {}) {
        if (!status.draft || status.saving) return;
        const originalStatus = status.draft.reviewStatus;
        const issueMode = isIssueEditing();
        const issueCode = issueMode ? status.issueContext : null;
        const issueIndexBefore = issueMode
            ? collectIssueGroupItems(issueCode).findIndex(
                  (entry) => entry.entityType === status.entityType && itemId(entry.item) === status.selectedId,
              )
            : -1;
        const preserveIssues = status.entityType === "people" && status.draft.record.identityPending === true;
        const previous = {
            reviewStatus: status.draft.reviewStatus,
            issues: clone(status.draft.issues || []),
        };
        status.draft.reviewStatus = "reviewed";
        if (!preserveIssues) status.draft.issues = [];
        syncImageHostingIssue();
        markDirty();
        const saved = await save({
            message: preserveIssues ? "Marcada como revisada; incidencias conservadas" : "Marcado como revisado",
        });
        if (!saved && status.draft) {
            status.draft.reviewStatus = previous.reviewStatus;
            status.draft.issues = previous.issues;
            renderEditor();
            return;
        }
        if (saved && options.advance) {
            if (issueMode) {
                advanceIssueAfterSave(issueCode, issueIndexBefore);
            } else {
                const targetStatus = originalStatus === "needs-review" ? "needs-review" : "autoverified";
                selectNextByStatus(targetStatus);
            }
        }
    }

    function selectNextByStatus(targetStatus) {
        if (status.saving) {
            toast("Guardando… espera un momento");
            return;
        }
        const group = currentItems()
            .filter((item) => item.reviewStatus === targetStatus)
            .sort((a, b) => itemTitle(a).localeCompare(itemTitle(b), "es"));
        const label = targetStatus === "autoverified" ? "autoverificados" : "pendientes";
        if (!group.length) {
            toast(`No hay ${label} en ${currentEntity().label.toLowerCase()}`);
            return;
        }
        const currentIndex = group.findIndex((item) => itemId(item) === status.selectedId);
        let next;
        if (currentIndex >= 0) {
            next = group[(currentIndex + 1) % group.length];
        } else {
            const currentItem = selectedItem();
            const currentTitle = currentItem ? itemTitle(currentItem) : "";
            next = currentTitle
                ? group.find((item) => itemTitle(item).localeCompare(currentTitle, "es") > 0) || group[0]
                : group[0];
        }
        selectRecord(itemId(next));
    }

    function selectAdjacentIssueRecord(step, options = {}) {
        const code = options.code || status.issueContext;
        if (!code) return;
        if (status.saving) {
            toast("Guardando… espera un momento");
            return;
        }
        const items = collectIssueGroupItems(code);
        if (!items.length) {
            toast("No quedan registros con esta incidencia");
            return;
        }
        const currentIndex = items.findIndex(
            (entry) => entry.entityType === status.entityType && itemId(entry.item) === status.selectedId,
        );
        let baseIndex = currentIndex;
        if (baseIndex < 0 && Number.isInteger(options.previousIndex) && options.previousIndex >= 0) {
            baseIndex = Math.min(options.previousIndex, items.length) - 1;
        }
        if (baseIndex < 0) {
            baseIndex = step > 0 ? -1 : 0;
        }
        const nextIndex = ((baseIndex + step) % items.length + items.length) % items.length;
        const next = items[nextIndex];
        openRecordFromIssues(next.entityType, itemId(next.item), code);
    }

    function advanceIssueAfterSave(code, previousIndex) {
        const items = collectIssueGroupItems(code);
        if (!items.length) {
            status.issueEditing = false;
            status.issueContext = null;
            status.draft = null;
            status.selectedId = null;
            status.dirty = false;
            renderAll();
            toast("No quedan registros con esta incidencia");
            return;
        }
        const currentIndex = items.findIndex(
            (entry) => entry.entityType === status.entityType && itemId(entry.item) === status.selectedId,
        );
        if (items.length === 1 && currentIndex === 0) {
            toast("Es el único registro con esta incidencia");
            return;
        }
        selectAdjacentIssueRecord(1, { code, previousIndex });
    }

    function selectRecord(id, force = false) {
        if (status.saving) {
            toast("Guardando… espera un momento");
            return;
        }
        if (!force && id !== status.selectedId && !guardUnsaved()) return;
        const item = findItem(status.entityType, id);
        if (!item) return;
        status.viewMode = "entities";
        status.issueEditing = false;
        status.issueContext = null;
        status.issueFilter = "all";
        status.selectedId = id;
        status.draft = clone(item);
        resetTmdbState(status.draft.record);
        status.dirty = false;
        renderAll();
    }

    function switchEntity(entityType) {
        if (entityType === status.entityType && status.viewMode === "entities") return;
        if (!guardUnsaved()) return;
        status.viewMode = "entities";
        status.issueEditing = false;
        status.issueContext = null;
        status.issueFilter = "all";
        status.entityType = entityType;
        status.search = "";
        status.statusFilter = "all";
        $("searchInput").value = "";
        const items = currentItems().slice().sort(compareItems);
        status.selectedId = items.length ? itemId(items[0]) : null;
        status.draft = items.length ? clone(items[0]) : null;
        resetTmdbState(status.draft ? status.draft.record : null);
        status.dirty = false;
        renderAll();
        $("recordList").scrollTop = 0;
    }

    function openIssuesView() {
        if (status.viewMode === "issues") {
            if (status.issueEditing) returnToIssuesOverview();
            return;
        }
        if (!guardUnsaved()) return;
        status.viewMode = "issues";
        status.issueEditing = false;
        status.issueContext = null;
        status.issueFilter = "all";
        status.search = "";
        $("searchInput").value = "";
        status.dirty = false;
        renderAll();
        $("recordList").scrollTop = 0;
    }

    function returnToIssuesOverview() {
        if (!guardUnsaved()) return;
        status.issueEditing = false;
        status.issueContext = null;
        status.draft = null;
        status.selectedId = null;
        status.dirty = false;
        renderAll();
        $("editorPane").scrollTop = 0;
    }

    function selectIssueFilter(code) {
        if (status.issueEditing && !guardUnsaved()) return;
        status.issueFilter = code;
        status.issueEditing = false;
        status.issueContext = null;
        status.draft = null;
        status.selectedId = null;
        status.dirty = false;
        const scrollTop = $("recordList").scrollTop;
        renderSidebar();
        $("recordList").scrollTop = scrollTop;
        renderIssuesOverview();
    }

    function openRecordFromIssues(entityType, id, code) {
        const item = findItem(entityType, id);
        if (!item) return;
        if (!guardUnsaved()) return;
        const issueCode = code && code !== "all" ? code : null;
        status.viewMode = "issues";
        status.issueEditing = true;
        status.issueContext = issueCode || status.issueContext || (status.issueFilter !== "all" ? status.issueFilter : null);
        if (issueCode) status.issueFilter = issueCode;
        status.entityType = entityType;
        status.selectedId = id;
        status.draft = clone(item);
        resetTmdbState(status.draft.record);
        status.dirty = false;
        renderAll();
        $("editorPane").scrollTop = 0;
    }

    function renderTopStats() {
        const counts = { "needs-review": 0, autoverified: 0, reviewed: 0 };
        let total = 0;
        for (const items of Object.values(status.data.entities)) {
            for (const item of items) {
                total += 1;
                if (counts[item.reviewStatus] !== undefined) counts[item.reviewStatus] += 1;
            }
        }
        const container = $("globalStats");
        container.replaceChildren(
            el("span", { class: "stat-pill" }, el("b", { text: total }), " registros"),
            el("span", { class: "stat-pill needs-review" }, el("b", { text: counts["needs-review"] }), " por revisar"),
            el("span", { class: "stat-pill autoverified" }, el("b", { text: counts.autoverified }), " autoverificados"),
            el("span", { class: "stat-pill reviewed" }, el("b", { text: counts.reviewed }), " revisados"),
        );
    }

    function filteredItems() {
        const query = fold(status.search.trim());
        return currentItems()
            .filter((item) => {
                if (status.statusFilter !== "all" && item.reviewStatus !== status.statusFilter) return false;
                if (!query) return true;
                const related = item.record.candidateId
                    ? item.record.filmIds.map((id) => findItem("films", id)?.record.title).join(" ")
                    : "";
                return fold([itemTitle(item), related, JSON.stringify(item)].join(" ")).includes(query);
            })
            .slice()
            .sort(compareItems);
    }

    function renderIssuesTab() {
        const button = $("issuesTab");
        if (!button) return;
        button.classList.toggle("active", status.viewMode === "issues");
        const count = $("issuesTotalCount");
        if (count) count.textContent = `${totalIssueCount()}`;
    }

    function renderIssueSidebar() {
        const list = $("recordList");
        const scrollTop = list.scrollTop;
        const groups = collectIssueGroups();
        const totalOccurrences = groups.reduce((sum, group) => sum + group.items.length, 0);
        $("statusFilters").replaceChildren();
        $("statusFilters").hidden = true;
        $("listMeta").textContent = `${groups.length} tipo${groups.length === 1 ? "" : "s"} · ${totalOccurrences} caso${totalOccurrences === 1 ? "" : "s"}`;
        if (!groups.length) {
            list.replaceChildren(
                el("p", {
                    class: "empty-note",
                    text: status.search.trim() ? "Sin coincidencias." : "No hay incidencias.",
                }),
            );
            return;
        }
        const rows = [
            el(
                "button",
                {
                    class: "issue-group-row all" + (status.issueFilter === "all" ? " active" : ""),
                    type: "button",
                    onclick: () => selectIssueFilter("all"),
                },
                el(
                    "span",
                    { class: "issue-group-row-main" },
                    el("span", { class: "issue-group-row-code", text: "Todas las incidencias" }),
                    el("span", { class: "issue-group-row-sub", text: "Agrupadas por tipo y entidad" }),
                ),
                el("span", { class: "issue-group-row-count", text: `${totalOccurrences}` }),
            ),
        ];
        for (const group of groups) {
            rows.push(
                el(
                    "button",
                    {
                        class: "issue-group-row" + (status.issueFilter === group.code ? " active" : ""),
                        type: "button",
                        title: `${issueExplanation(group.code)} · ${group.code}`,
                        onclick: () => selectIssueFilter(group.code),
                    },
                    el(
                        "span",
                        { class: "issue-group-row-main" },
                        el("span", { class: "issue-group-row-title", text: issueExplanation(group.code) }),
                        el(
                            "span",
                            { class: "issue-group-row-meta" },
                            el("code", { class: "issue-group-row-code", text: group.code }),
                            el("span", { class: "issue-group-row-sub", text: issueEntitySummary(group) }),
                        ),
                    ),
                    el("span", { class: "issue-group-row-count", text: `${group.items.length}` }),
                ),
            );
        }
        list.replaceChildren(...rows);
        list.scrollTop = scrollTop;
    }

    function renderSidebar() {
        renderIssuesTab();
        const tabs = $("entityTabs");
        tabs.replaceChildren(
            ...status.schema.entities.map((entity) => {
                const count = (status.data.entities[entity.id] || []).length;
                return el(
                    "button",
                    {
                        class: "entity-tab" + (entity.id === status.entityType && status.viewMode === "entities" ? " active" : ""),
                        type: "button",
                        onclick: () => switchEntity(entity.id),
                    },
                    el("span", { text: ENTITY_ICONS[entity.id] || "•" }),
                    el("span", { text: entity.label }),
                    el("span", { class: "tab-count", text: `${count}` }),
                );
            }),
        );

        if (status.viewMode === "issues") {
            renderIssueSidebar();
            return;
        }
        $("statusFilters").hidden = false;

        const counts = { all: currentItems().length };
        for (const entry of status.schema.statuses) {
            counts[entry.id] = currentItems().filter((item) => item.reviewStatus === entry.id).length;
        }
        const filterOptions = [{ id: "all", label: "Todo" }, ...status.schema.statuses];
        $("statusFilters").replaceChildren(
            ...filterOptions.map((entry) =>
                el("button", {
                    class: "filter-chip" + (status.statusFilter === entry.id ? " active" : ""),
                    type: "button",
                    text: `${entry.label} ${counts[entry.id] ?? 0}`,
                    onclick: () => {
                        status.statusFilter = entry.id;
                        renderSidebar();
                    },
                }),
            ),
        );

        const visible = filteredItems();
        $("listMeta").textContent = `${visible.length} de ${currentItems().length} ${currentEntity().label.toLowerCase()}`;
        const list = $("recordList");
        if (!visible.length) {
            list.replaceChildren(el("p", { class: "empty-note", text: "Sin coincidencias." }));
            return;
        }
        list.replaceChildren(
            ...visible.map((item) => {
                const record = item.record;
                const subParts = [];
                if (record.candidateId) subParts.push(record.venue, record.locality);
                if (status.entityType === "films" && record.year) subParts.push(record.year);
                if (status.entityType === "activities" && record.category) subParts.push(record.category);
                if (status.entityType === "people" && record.role) subParts.push(record.role);
                if (status.entityType === "venues" && record.locality) subParts.push(record.locality);
                return el(
                    "button",
                    {
                        class: "record-row" + (itemId(item) === status.selectedId ? " active" : ""),
                        type: "button",
                        onclick: () => selectRecord(itemId(item)),
                    },
                    el("span", { class: `status-dot ${item.reviewStatus}` }),
                    el(
                        "span",
                        { class: "record-main" },
                        el("span", { class: "record-title", text: itemTitle(item) }),
                        el(
                            "span",
                            { class: "record-sub" },
                            ...subParts.map((part) => el("span", { text: String(part) })),
                            item.issues && item.issues.length
                                ? el("span", {
                                      class: "issue-count",
                                      text: `${item.issues.length} incidencia${item.issues.length === 1 ? "" : "s"}`,
                                      title: item.issues.map((issue) => `${issue}: ${issueExplanation(issue)}`).join("\n"),
                                  })
                                : null,
                        ),
                    ),
                );
            }),
        );
    }

    function markField(field, isMeta, value) {
        if (isMeta) {
            status.draft[field.key] = value;
        } else {
            status.draft.record[field.key] = value;
        }
        markDirty();
    }

    function fieldValue(field, isMeta) {
        return isMeta ? status.draft[field.key] : status.draft.record[field.key];
    }

    function buildTagEditor(field, isMeta) {
        const container = el("div", { class: "tag-editor" });
        const relation = field.type === "relations";
        const relationItems = relation ? status.data.entities[field.relationEntity] || [] : [];

        function draw() {
            const current = asArray(fieldValue(field, isMeta)).map(String);
            const list = el("div", { class: "tag-list" });
            for (const value of current) {
                let label = value;
                if (relation) {
                    const related = relationItems.find((item) => itemId(item) === value);
                    if (related) label = itemTitle(related);
                }
                list.append(
                    el(
                        "span",
                        { class: "tag" },
                        el("span", { text: label, title: value }),
                        el("button", {
                            type: "button",
                            text: "×",
                            title: "Quitar",
                            onclick: () => {
                                markField(field, isMeta, current.filter((entry) => entry !== value));
                                draw();
                            },
                        }),
                    ),
                );
            }
            const rows = [];
            if (list.childNodes.length) rows.push(list);
            if (relation) {
                const remaining = relationItems
                    .filter((item) => !current.includes(itemId(item)))
                    .sort((a, b) => itemTitle(a).localeCompare(itemTitle(b), "es"));
                const select = el("select", { "aria-label": `Añadir ${field.label}` });
                if (!remaining.length) {
                    select.append(el("option", { value: "", text: "Sin más opciones" }));
                    select.disabled = true;
                } else {
                    select.append(el("option", { value: "", text: "Elegir…" }));
                    for (const item of remaining) {
                        select.append(el("option", { value: itemId(item), text: `${itemTitle(item)} (${itemId(item)})` }));
                    }
                }
                const addButton = el("button", {
                    class: "btn small",
                    type: "button",
                    text: "Añadir",
                    onclick: () => {
                        if (!select.value) return;
                        markField(field, isMeta, [...current, select.value]);
                        draw();
                    },
                });
                rows.push(el("div", { class: "tag-input-row" }, select, addButton));
            } else {
                const input = el("input", { type: "text", placeholder: "Añadir…", "aria-label": `Añadir ${field.label}` });
                const addValue = () => {
                    const value = input.value.trim();
                    if (!value) return;
                    if (!current.includes(value)) {
                        markField(field, isMeta, [...current, value]);
                    }
                    draw();
                    const nextInput = container.querySelector(".tag-input-row input");
                    if (nextInput) nextInput.focus();
                };
                input.addEventListener("keydown", (event) => {
                    if (event.key === "Enter") {
                        event.preventDefault();
                        addValue();
                    }
                });
                rows.push(
                    el(
                        "div",
                        { class: "tag-input-row" },
                        input,
                        el("button", { class: "btn small", type: "button", text: "Añadir", onclick: addValue }),
                    ),
                );
            }
            container.replaceChildren(...rows);
        }
        draw();
        return container;
    }

    function buildField(field, isMeta = false) {
        const value = fieldValue(field, isMeta);
        const fieldNode = el("div", {
            class: "field" + (field.type === "textarea" || field.type === "relations" ? " wide" : ""),
        });
        fieldNode.append(
            el(
                "label",
                { class: "field-label" },
                el("span", { text: field.label }),
                el("span", { class: "field-key", text: field.key }),
            ),
        );
        const control = el("div", { class: "field-control" });

        if (field.type === "array" || field.type === "relations") {
            control.append(buildTagEditor(field, isMeta));
        } else if (field.type === "boolean") {
            const checkbox = el("input", {
                type: "checkbox",
                checked: Boolean(value),
                disabled: Boolean(field.readonly),
            });
            checkbox.addEventListener("change", () => {
                markField(field, isMeta, checkbox.checked);
            });
            control.append(
                el(
                    "label",
                    { class: "checkbox-control" },
                    checkbox,
                    el("span", { text: "Marcar como persona por definir" }),
                ),
            );
        } else if (field.type === "textarea") {
            const textarea = el("textarea", {
                rows: field.rows || 4,
                value: value ?? "",
                disabled: Boolean(field.readonly),
            });
            textarea.addEventListener("input", () => {
                markField(field, isMeta, textarea.value === "" && field.nullable ? null : textarea.value);
            });
            control.append(textarea);
        } else if (field.type === "venue" || field.type === "access") {
            const isVenue = field.type === "venue";
            const choices = isVenue
                ? status.data.entities.venues.map(({record}) => [record.id, record.name + " · " + record.locality])
                : [["unknown", "Sin confirmar"], ["free-capacity", "Gratuito hasta completar aforo"],
                   ["free-reservation", "Gratuito con reserva"], ["paid", "De pago"], ["restricted", "Restringido"]];
            const select = el("select", {"aria-label": field.label},
                ...choices.map(([id, text]) => el("option", {value: id, text, selected: id === value})));
            select.addEventListener("change", () => {
                markField(field, isMeta, select.value);
                const record = status.draft.record;
                if (isVenue) {
                    const venue = findItem("venues", select.value).record;
                    record.venue = venue.name;
                    record.locality = venue.locality;
                } else {
                    record.priceCurrency = select.value === "paid" ? "EUR" : null;
                    if (!record.priceCurrency) record.priceAmount = null;
                }
                renderEditor();
            });
            control.append(select);
        } else if (["date", "time", "number"].includes(field.type)) {
            const input = el("input", {type: field.type, value: value ?? "", "aria-label": field.label});
            if (field.type === "number") {
                input.step = "0.01";
                input.min = "0.01";
                input.disabled = status.draft.record.accessType !== "paid";
            }
            input.addEventListener("input", () => markField(field, isMeta, field.type === "number"
                ? (input.value ? input.valueAsNumber : null) : input.value));
            control.append(input);
        } else if (field.type === "integer") {
            const input = el("input", {
                type: "number",
                step: "1",
                value: value ?? "",
                disabled: Boolean(field.readonly),
            });
            input.addEventListener("input", () => {
                if (input.value === "") {
                    markField(field, isMeta, null);
                } else {
                    const parsed = Number.parseInt(input.value, 10);
                    markField(field, isMeta, Number.isNaN(parsed) ? null : parsed);
                }
            });
            control.append(input);
        } else {
            const attrs = {
                type: "text",
                value: value ?? "",
                disabled: Boolean(field.readonly),
                placeholder: field.nullable ? "—" : "",
            };
            if (field.suggestions && field.suggestions.length) {
                const listId = `list-${status.entityType}-${isMeta ? "meta-" : ""}${field.key}`;
                attrs.list = listId;
                fieldNode.append(
                    el(
                        "datalist",
                        { id: listId },
                        ...field.suggestions.map((suggestion) => el("option", { value: suggestion })),
                    ),
                );
            }
            const input = el("input", attrs);
            input.addEventListener("input", () => {
                markField(field, isMeta, input.value === "" && field.nullable ? null : input.value);
            });
            if (!isMeta && field.key === "imageUrl" && ["films", "people"].includes(status.entityType)) {
                input.addEventListener("change", () => {
                    syncImageHostingIssue();
                    renderEditor();
                });
            }
            control.append(input);
        }
        fieldNode.append(control);

        let help = field.help || "";
        if (field.key === "category" && status.draft.suggestedCategory) {
            help = `Sugerencia de normalización: ${status.draft.suggestedCategory}`;
        }
        if (help) {
            fieldNode.append(el("div", { class: "field-help", text: help }));
        }
        return fieldNode;
    }

    function buildIssuesCard() {
        const card = el("section", { class: "card" });
        const issues = status.draft.issues || [];
        card.append(
            el(
                "h2",
                { class: "card-title" },
                el("span", { text: "Incidencias" }),
                el("span", { text: `${issues.length}` }),
            ),
        );
        if (!issues.length) {
            card.append(el("p", { class: "empty-note", text: "Sin incidencias. Puedes marcar el registro como revisado." }));
        } else {
            const list = el("div", { class: "issues-list" });
            issues.forEach((issue, index) => {
                list.append(
                    el(
                        "div",
                        { class: "issue-row" },
                        el(
                            "div",
                            { class: "issue-body" },
                            el("code", { text: issue }),
                            el("div", { class: "issue-explanation", text: issueExplanation(issue) }),
                        ),
                        el("button", {
                            type: "button",
                            text: "×",
                            title: "Quitar incidencia",
                            onclick: () => {
                                status.draft.issues.splice(index, 1);
                                markDirty();
                                renderEditor();
                            },
                        }),
                    ),
                );
            });
            card.append(list);
        }
        const knownIssues = Object.keys(status.schema.issueExplanations || {});
        const availableIssues = knownIssues.filter((code) => !issues.includes(code));
        if (availableIssues.length) {
            const select = el("select", { class: "issue-select", "aria-label": "Elegir incidencia existente" });
            select.append(el("option", { value: "", text: "Elegir una incidencia existente…" }));
            for (const code of availableIssues) {
                select.append(el("option", { value: code, text: issueExplanation(code) }));
            }
            const preview = el("div", {
                class: "issue-selection-help",
                text: "Selecciona una incidencia para ver su código.",
            });
            select.addEventListener("change", () => {
                preview.textContent = select.value ? `Código: ${select.value}` : "Selecciona una incidencia para ver su código.";
            });
            const addSelected = () => {
                const value = select.value;
                if (!value) return;
                status.draft.issues = status.draft.issues || [];
                if (!status.draft.issues.includes(value)) {
                    status.draft.issues.push(value);
                    markDirty();
                    renderEditor();
                }
            };
            card.append(
                el(
                    "div",
                    { class: "issue-existing-row" },
                    select,
                    el("button", { class: "btn small", type: "button", text: "Añadir", onclick: addSelected }),
                    preview,
                ),
            );
        } else {
            card.append(el("p", { class: "empty-note", text: "No quedan incidencias conocidas por añadir." }));
        }
        const input = el("input", { type: "text", placeholder: "Código de incidencia personalizada…", "aria-label": "Nueva incidencia personalizada" });
        const addIssue = () => {
            const value = input.value.trim();
            if (!value) return;
            status.draft.issues = status.draft.issues || [];
            if (status.draft.issues.includes(value)) {
                toast("La incidencia ya está añadida");
                return;
            }
            status.draft.issues.push(value);
            markDirty();
            renderEditor();
        };
        input.addEventListener("keydown", (event) => {
            if (event.key === "Enter") {
                event.preventDefault();
                addIssue();
            }
        });
        card.append(
            el("div", { class: "issue-custom-label", text: "O añade una personalizada:" }),
            el(
                "div",
                { class: "issue-add-row" },
                input,
                el("button", { class: "btn small", type: "button", text: "Añadir personalizada", onclick: addIssue }),
            ),
        );
        return card;
    }

    function createSourceDetails(url) {
        const details = el("details", { class: "source-details" });
        const body = el("div");
        details.append(el("summary", { text: "Ver texto original extraído" }), body);
        const load = async () => {
            if (body.dataset.loaded === "1" || body.dataset.loading === "1") return;
            body.dataset.loading = "1";
            body.replaceChildren(el("p", { class: "empty-note", text: "Cargando…" }));
            try {
                const response = await fetch(`/api/source-page?url=${encodeURIComponent(url)}`);
                const page = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(page.error || `Error ${response.status}`);
                body.dataset.loaded = "1";
                const text = page.text || "";
                const heading = el(
                    "div",
                    { class: "source-box" },
                    el("div", { class: "source-label", text: "Texto extraído del inventario" }),
                    createCopyButton("Copiar texto", () => text),
                );
                const pre = el("pre", { class: "source-text", text: text || "(sin texto)" });
                body.replaceChildren(heading, pre);
                if (page.images && page.images.length) {
                    body.append(el("p", { class: "empty-note", text: `${page.images.length} imágenes enlazadas en la página original.` }));
                }
            } catch (error) {
                body.dataset.loading = "0";
                body.replaceChildren(el("p", { class: "empty-note", text: error.message }));
            }
        };
        details.addEventListener("toggle", () => {
            if (details.open) load();
        });
        return details;
    }

    function renderTmdbResults(container) {
        container.replaceChildren();
        if (status.tmdbLoading) {
            container.append(el("p", { class: "empty-note", text: "Buscando en TMDB…" }));
            return;
        }
        if (status.tmdbError) {
            container.append(el("div", { class: "tmdb-error", text: status.tmdbError }));
            return;
        }
        if (!status.tmdbResults) return;
        if (!status.tmdbResults.length) {
            container.append(el("p", { class: "empty-note", text: "Sin resultados en TMDB." }));
            return;
        }
        if (status.tmdbYearFallback) {
            container.append(
                el("p", { class: "empty-note", text: "No hubo resultados para ese año; se muestran resultados de otros años." }),
            );
        }
        for (const result of status.tmdbResults) {
            const selected = status.draft && status.draft.record.tmdbUrl === result.tmdbUrl;
            const resultNode = el("div", { class: "tmdb-result" + (selected ? " selected" : "") });
            if (result.posterUrl) {
                const poster = el("img", {
                    class: "tmdb-poster",
                    src: result.posterUrl,
                    alt: result.title || "Cartel de TMDB",
                    loading: "lazy",
                });
                poster.addEventListener("error", () => {
                    poster.replaceWith(el("div", { class: "tmdb-poster", text: "Sin imagen" }));
                });
                resultNode.append(poster);
            } else {
                resultNode.append(el("div", { class: "tmdb-poster", text: "Sin imagen" }));
            }
            const subParts = [
                result.year,
                result.directors && result.directors.length ? `Dir. ${result.directors.join(", ")}` : null,
                result.originalTitle && result.originalTitle !== result.title ? result.originalTitle : null,
                result.originalLanguage,
            ].filter(Boolean);
            const matchBadges = el("div", { class: "tmdb-matches" });
            if (result.directorMatch) matchBadges.append(el("span", { class: "tmdb-match", text: "coincide dirección" }));
            if (result.yearMatch) matchBadges.append(el("span", { class: "tmdb-match", text: "coincide año" }));
            resultNode.append(
                el(
                    "div",
                    { class: "tmdb-info" },
                    el("div", { class: "tmdb-title", text: result.title || "Sin título" }),
                    subParts.length ? el("div", { class: "tmdb-sub", text: subParts.join(" · ") }) : null,
                    matchBadges.childNodes.length ? matchBadges : null,
                    result.overview
                        ? el("div", { class: "tmdb-overview", text: result.overview, title: result.overview })
                        : null,
                    el(
                        "div",
                        { class: "tmdb-actions" },
                        el("button", {
                            class: "btn small" + (selected ? "" : " primary"),
                            type: "button",
                            text: selected ? "Seleccionada" : "Usar esta ficha",
                            disabled: selected,
                            onclick: () => {
                                status.draft.record.tmdbUrl = result.tmdbUrl;
                                markDirty();
                                renderEditor();
                                toast("Ficha de TMDB incorporada al registro");
                            },
                        }),
                        el("a", {
                            class: "btn small ghost",
                            href: result.tmdbUrl,
                            target: "_blank",
                            rel: "noopener noreferrer",
                            text: "Abrir en TMDB",
                        }),
                    ),
                ),
            );
            container.append(resultNode);
        }
    }

    async function runTmdbSearch(resultsBox, button) {
        const query = (status.tmdbQuery || "").trim();
        if (!query) {
            status.tmdbError = "Escribe un título para buscar en TMDB.";
            status.tmdbResults = null;
            renderTmdbResults(resultsBox);
            return;
        }
        const recordId = status.draft ? itemId(status.draft) : null;
        const params = new URLSearchParams({ q: query });
        const year = (status.tmdbYear || "").trim();
        if (year) params.set("year", year);
        const directors = status.draft && Array.isArray(status.draft.record.directors) ? status.draft.record.directors : [];
        for (const director of directors) {
            if (director && String(director).trim()) params.append("director", String(director).trim());
        }
        status.tmdbLoading = true;
        status.tmdbError = "";
        status.tmdbResults = null;
        status.tmdbYearFallback = false;
        if (button) {
            button.disabled = true;
            button.textContent = "Buscando…";
        }
        renderTmdbResults(resultsBox);
        try {
            const response = await fetch(`/api/tmdb/search?${params.toString()}`);
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.error || `Error ${response.status}`);
            if (status.draft && itemId(status.draft) === recordId) {
                status.tmdbResults = data.results || [];
                status.tmdbYearFallback = Boolean(data.yearFallback);
            }
        } catch (error) {
            if (status.draft && itemId(status.draft) === recordId) {
                status.tmdbError = error.message || "No se pudo buscar en TMDB";
            }
        } finally {
            status.tmdbLoading = false;
            if (button) {
                button.disabled = false;
                button.textContent = "Buscar en TMDB";
            }
            if (status.draft && itemId(status.draft) === recordId) {
                const currentBox = document.querySelector(".tmdb-results");
                renderTmdbResults(currentBox || resultsBox);
            }
        }
    }

    function buildTmdbBox() {
        const box = el(
            "div",
            { class: "source-box tmdb-box" },
            el("div", { class: "source-label", text: "Buscar en TMDB" }),
        );
        const input = el("input", {
            type: "text",
            value: status.tmdbQuery || "",
            placeholder: "Título de la película",
            "aria-label": "Título a buscar en TMDB",
        });
        input.addEventListener("input", () => {
            status.tmdbQuery = input.value;
        });
        const yearInput = el("input", {
            type: "number",
            value: status.tmdbYear || "",
            placeholder: "Año",
            min: "1888",
            max: "2100",
            "aria-label": "Año para priorizar en TMDB",
        });
        yearInput.addEventListener("input", () => {
            status.tmdbYear = yearInput.value;
        });
        const resultsBox = el("div", { class: "tmdb-results" });
        const button = el("button", {
            class: "btn small primary",
            type: "button",
            text: "Buscar en TMDB",
            disabled: status.tmdbLoading,
        });
        const search = () => runTmdbSearch(resultsBox, button);
        button.addEventListener("click", search);
        for (const field of [input, yearInput]) {
            field.addEventListener("keydown", (event) => {
                if (event.key === "Enter") {
                    event.preventDefault();
                    search();
                }
            });
        }
        const directors = status.draft && Array.isArray(status.draft.record.directors)
            ? status.draft.record.directors.filter(Boolean)
            : [];
        box.append(el("div", { class: "tmdb-search-row" }, input));
        if (directors.length) {
            box.append(el("div", { class: "field-help", text: `Dirección a priorizar: ${directors.join(", ")}` }));
        }
        box.append(
            el("div", { class: "tmdb-search-row" }, yearInput, button),
            resultsBox,
        );
        renderTmdbResults(resultsBox);
        return box;
    }

    function formatMetaValue(value) {
        if (value === undefined || value === null || value === "") return "";
        if (Array.isArray(value)) {
            return value.map((entry) => formatMetaValue(entry)).filter(Boolean).join(", ");
        }
        if (typeof value === "object") {
            if (typeof value.label === "string" && value.label.trim()) return value.label;
            return Object.entries(value)
                .filter(([, entry]) => entry !== undefined && entry !== null && entry !== "")
                .map(([key, entry]) => `${key}: ${formatMetaValue(entry)}`)
                .join(" · ");
        }
        return String(value);
    }

    function buildMetaList(rows) {
        const list = el("dl", { class: "meta-list" });
        for (const [label, value] of rows) {
            const text = formatMetaValue(value);
            if (!text) continue;
            list.append(el("dt", { text: label }), el("dd", { text }));
        }
        return list;
    }

    function provenanceTarget(key) {
        if (status.entityType === "venues") {
            if (key === "sourceName") return { scope: "record", key: "name", label: "Usar como nombre" };
            if (key === "sourceLocality") return { scope: "record", key: "locality", label: "Usar como localidad" };
            if (key === "sourceAddress") return { scope: "meta", key: "verifiedAddress", label: "Usar como dirección verificada" };
        }
        if (status.entityType === "activities") {
            if (key === "sourceCategory" || key === "suggestedCategory") {
                return { scope: "record", key: "category", label: "Usar como categoría" };
            }
        }
        return null;
    }

    function provenanceAlreadyApplied(value, target) {
        const current = target.scope === "meta" ? status.draft[target.key] : status.draft.record[target.key];
        return String(current ?? "").trim() === String(value ?? "").trim();
    }

    function applyProvenance(value, target) {
        if (target.scope === "meta") {
            status.draft[target.key] = value;
        } else {
            status.draft.record[target.key] = value;
        }
        markDirty();
        renderEditor();
        toast("Dato de procedencia incorporado");
    }

    function buildProvenanceBox() {
        const rows = [
            ["sourceCategory", "Categoría de origen"],
            ["suggestedCategory", "Categoría sugerida"],
            ["sourceSchedule", "Horario de origen"],
            ["sourceText", "Programa original"],
            ["sourceOdsRow", "Fila del ODS por días"],
            ["verificationNote", "Nota de verificación"],
            ["sourceVenueLabel", "Sede en la ficha"],
            ["sourceName", "Nombre de origen"],
            ["sourceAddress", "Dirección de origen"],
            ["sourceLocality", "Localidad de origen"],
            ["sourceParticipant", "Participante en la fuente"],
        ];
        const list = el("dl", { class: "meta-list" });
        for (const [key, label] of rows) {
            const value = status.draft[key];
            const text = formatMetaValue(value);
            if (!text) continue;
            const dd = el("dd", { text });
            const target = provenanceTarget(key);
            if (target && typeof value === "string") {
                const applied = provenanceAlreadyApplied(value, target);
                dd.append(
                    " ",
                    el("button", {
                        class: "btn small use-btn",
                        type: "button",
                        text: applied ? "Aplicado" : "Incorporar",
                        title: target.label,
                        disabled: applied,
                        onclick: () => applyProvenance(value, target),
                    }),
                );
            }
            list.append(el("dt", { text: label }), dd);
        }
        if (!list.childNodes.length) return null;
        return el(
            "div",
            { class: "source-box" },
            el("div", { class: "source-label", text: "Procedencia inmediata" }),
            list,
        );
    }

    function buildContextCard() {
        const card = el("section", { class: "card context-card" });
        const record = status.draft.record;
        const sourceUrls = [...new Set([record.pageUrl, ...asArray(status.draft.sourceUrls)].filter(Boolean))];
        const pdfMatches = asArray(status.draft.sourcePdfPages).map((pdfPage) => ({pdfPage}));
        if (status.entityType === "films") {
            const report = status.filmReviewById.get(record.id);
            for (const match of asArray(report && report.pdfMatches)) {
                if (match && Number.isInteger(match.pdfPage) && !pdfMatches.some((entry) => entry.pdfPage === match.pdfPage)) {
                    pdfMatches.push(match);
                }
            }
            pdfMatches.sort((a, b) => a.pdfPage - b.pdfPage);
        }
        card.append(
            el(
                "h2",
                { class: "card-title" },
                el("span", { text: "Fuentes y contexto" }),
                createCopyButton("Copiar JSON", () => JSON.stringify(status.draft, null, 2)),
            ),
        );

        if (record.imageUrl) {
            const image = el("img", {
                class: "main-image",
                src: record.imageUrl,
                alt: record.title || record.name || "Imagen",
                loading: "lazy",
            });
            image.addEventListener("error", () => image.remove());
            card.append(image);
        }

        const external = el(
            "div",
            { class: "source-box" },
            el("div", { class: "source-label", text: "Buscar fuera" }),
            el(
                "div",
                { class: "external-links" },
                ...externalLinks().map((link) =>
                    el("a", {
                        class: "external-link",
                        href: link.url,
                        target: "_blank",
                        rel: "noopener noreferrer",
                        text: link.label,
                    }),
                ),
            ),
        );
        if (status.entityType !== "screenings") card.append(external);
        const links = [];
        if (record.candidateId) {
            links.push(["venues", record.venueId]);
            for (const id of record.filmIds) links.push(["films", id]);
            for (const id of record.activityIds) links.push(["activities", id]);
        } else if (status.entityType !== "people") {
            for (const pass of [...(status.data.entities.screenings || [])].sort(compareItems)) {
                const r = pass.record;
                const ids = {films: r.filmIds, activities: r.activityIds, venues: [r.venueId]};
                if (ids[status.entityType]?.includes(record.id)) links.push(["screenings", itemId(pass)]);
            }
        }
        if (links.length) {
            const chips = el("div", {class: "related-list"});
            for (const [type, id] of links) {
                const related = findItem(type, id);
                if (!related) continue;
                chips.append(el("button", {
                    class: "related-chip", type: "button",
                    text: itemTitle(related) + (type === "screenings" ? " · " + related.record.venue : ""),
                    onclick: () => jumpTo(type, id),
                }));
            }
            card.append(el("div", {class: "source-box"},
                el("div", {class: "source-label", text: record.candidateId ? "Sede y contenidos" : "Pases relacionados"}), chips));
        }

        if (status.entityType === "films") {
            card.append(buildTmdbBox());
        }

        if (sourceUrls.length || pdfMatches.length) {
            const sourceBox = el(
                "div",
                { class: "source-box" },
                el("div", { class: "source-label", text: "Fuentes de origen" }),
            );
            if (sourceUrls.length) {
                const links = el("div", { class: "source-links" });
                for (const url of sourceUrls) {
                    links.append(
                        el("a", {
                            href: url,
                            target: "_blank",
                            rel: "noopener noreferrer",
                            text: url,
                        }),
                    );
                }
                sourceBox.append(links);
            }
            if (pdfMatches.length) {
                const pdfLinks = el("div", { class: "source-links pdf-links" });
                for (const match of pdfMatches) {
                    const flags = [];
                    if (match.yearPresent === true) flags.push("año ✓");
                    else if (match.yearPresent === false) flags.push("año —");
                    if (match.durationPresent === true) flags.push("duración ✓");
                    else if (match.durationPresent === false) flags.push("duración —");
                    pdfLinks.append(
                        el("a", {
                            href: `/sources/programa-web-MUSOC2027.pdf#page=${match.pdfPage}`,
                            target: "_blank",
                            rel: "noopener noreferrer",
                            title: `Abrir el programa PDF en la página ${match.pdfPage}${flags.length ? ` (${flags.join(", ")})` : ""}`,
                            text: `Programa PDF · pág. ${match.pdfPage}${flags.length ? ` (${flags.join(", ")})` : ""}`,
                        }),
                    );
                }
                sourceBox.append(
                    el("div", { class: "source-sublabel", text: "Cotejo en el PDF" }),
                    pdfLinks,
                );
            }
            card.append(sourceBox);
        }

        const imageCandidates = [...asArray(status.draft.posterCandidates), ...asArray(status.draft.imageCandidates)];
        const videoCandidates = asArray(status.draft.videoCandidates);
        if (imageCandidates.length) {
            const grid = el("div", { class: "thumb-grid" });
            const imageLabel = status.entityType === "films" ? "cartel" : "imagen";
            for (const candidate of imageCandidates) {
                const url = candidateUrl(candidate);
                if (!url) continue;
                const image = el("img", {
                    src: url,
                    alt: candidateAlt(candidate) || "Candidato de imagen",
                    loading: "lazy",
                });
                const thumbCard = el("div", { class: "thumb-card" });
                image.addEventListener("error", () => thumbCard.remove());
                const inUse = record.imageUrl === url;
                thumbCard.append(
                    el(
                        "a",
                        {
                            class: "thumb-link",
                            href: url,
                            target: "_blank",
                            rel: "noopener noreferrer",
                            title: url,
                        },
                        image,
                        el("div", { class: "thumb-caption", text: candidateAlt(candidate) || "Abrir imagen" }),
                    ),
                    el("button", {
                        class: "btn small use-btn",
                        type: "button",
                        text: inUse ? "En uso" : `Usar como ${imageLabel}`,
                        disabled: inUse,
                        onclick: () => {
                            status.draft.record.imageUrl = url;
                            syncImageHostingIssue();
                            markDirty();
                            renderEditor();
                            toast(`${imageLabel === "cartel" ? "Cartel" : "Imagen"} incorporado al registro`);
                        },
                    }),
                );
                grid.append(thumbCard);
            }
            if (grid.childNodes.length) {
                card.append(
                    el("div", { class: "source-box" }, el("div", { class: "source-label", text: "Imágenes candidatas" }), grid),
                );
            }
        }
        if (videoCandidates.length || record.trailerUrl) {
            const links = el("div", { class: "source-links" });
            const videos = [...videoCandidates].filter(Boolean);
            const renderedUrls = new Set();
            for (const candidate of videos) {
                const url = candidateUrl(candidate);
                if (!url || renderedUrls.has(url)) continue;
                renderedUrls.add(url);
                const watchUrl = url.replace("youtube.com/embed/", "youtube.com/watch?v=");
                const row = el(
                    "div",
                    { class: "video-row" },
                    el("a", { href: watchUrl, target: "_blank", rel: "noopener noreferrer", text: watchUrl }),
                );
                if (status.entityType === "films" && Object.prototype.hasOwnProperty.call(record, "trailerUrl")) {
                    const inUse = record.trailerUrl === url;
                    row.append(
                        el("button", {
                            class: "btn small use-btn",
                            type: "button",
                            text: inUse ? "En uso" : "Usar como tráiler",
                            disabled: inUse,
                            onclick: () => {
                                status.draft.record.trailerUrl = url;
                                markDirty();
                                renderEditor();
                                toast("Tráiler incorporado al registro");
                            },
                        }),
                    );
                }
                links.append(row);
            }
            if (record.trailerUrl && !renderedUrls.has(record.trailerUrl)) {
                const watchUrl = record.trailerUrl.replace("youtube.com/embed/", "youtube.com/watch?v=");
                links.append(
                    el(
                        "div",
                        { class: "video-row" },
                        el("a", { href: watchUrl, target: "_blank", rel: "noopener noreferrer", text: `${watchUrl} (actual)` }),
                    ),
                );
            }
            if (links.childNodes.length) {
                card.append(
                    el("div", { class: "source-box" }, el("div", { class: "source-label", text: "Vídeo / tráiler" }), links),
                );
            }
        }

        if (status.entityType === "films") {
            const report = status.filmReviewById.get(record.id);
            if (report) {
                const pdfPages = asArray(report.pdfMatches).map((match) => {
                    const flags = [];
                    flags.push(match.yearPresent ? "año ✓" : "año —");
                    flags.push(match.durationPresent ? "duración ✓" : "duración —");
                    return `p. ${match.pdfPage} (${flags.join(", ")})`;
                });
                const rows = [
                    ["Estado del cotejo", report.reviewStatus],
                    ["Año", report.yearCheck],
                    ["Año web", report.webYear],
                    ["Duración web", report.webDurationMinutes ? `${report.webDurationMinutes} min` : null],
                    ["Apariciones en PDF", pdfPages.join("; ")],
                    ["Alertas", asArray(report.reviewFlags).join("\n")],
                    ["Estado de medios", report.mediaReviewStatus],
                    [
                        "Incidencias de origen",
                        asArray(report.sourceIssues).map((code) => `${issueExplanation(code)} (${code})`),
                    ],
                ];
                card.append(
                    el(
                        "div",
                        { class: "source-box" },
                        el("div", { class: "source-label", text: "Cotejo con el PDF" }),
                        buildMetaList(rows),
                    ),
                );
            }
            const relatedActivities = (status.data.entities.activities || []).filter((activity) =>
                asArray(activity.record.filmIds).includes(record.id),
            );
            if (relatedActivities.length) {
                const chips = el(
                    "div",
                    { class: "related-list" },
                    ...relatedActivities.map((activity) =>
                        el("button", {
                            class: "related-chip",
                            type: "button",
                            text: itemTitle(activity),
                            onclick: () => jumpTo("activities", activity.record.id),
                        }),
                    ),
                );
                card.append(
                    el("div", { class: "source-box" }, el("div", { class: "source-label", text: "Actividades relacionadas" }), chips),
                );
            }
        }

        const provenanceBox = buildProvenanceBox();
        if (provenanceBox) card.append(provenanceBox);

        if (sourceUrls.length) {
            card.append(el("div", { class: "source-box" }, createSourceDetails(record.pageUrl || sourceUrls[0])));
        }

        const raw = el("details", { class: "raw-json" }, el("summary", { text: "JSON del candidato" }));
        raw.append(el("pre", { text: JSON.stringify(status.draft, null, 2) }));
        card.append(raw);
        return card;
    }

    function buildIssueGroupCard(group) {
        const card = el("section", { class: "issue-group-card" });
        card.append(
            el(
                "div",
                { class: "issue-group-head" },
                el(
                    "div",
                    { class: "issue-group-title-row" },
                    el("h2", { class: "issue-group-title", text: issueExplanation(group.code) }),
                    el("span", {
                        class: "issue-group-count",
                        text: `${group.items.length} caso${group.items.length === 1 ? "" : "s"}`,
                    }),
                ),
                el(
                    "div",
                    { class: "issue-group-meta" },
                    el("code", { text: group.code }),
                    el("span", { class: "issue-group-breakdown", text: issueEntitySummary(group) }),
                ),
            ),
        );
        const body = el("div", { class: "issue-group-body" });
        for (const entity of status.schema.entities) {
            const items = group.byEntity.get(entity.id);
            if (!items || !items.length) continue;
            body.append(
                el(
                    "div",
                    { class: "issue-entity-block" },
                    el(
                        "h3",
                        { class: "issue-entity-title" },
                        el("span", { text: entity.label }),
                        el("span", { class: "issue-entity-count", text: `${items.length}` }),
                    ),
                    el(
                        "div",
                        { class: "issue-records" },
                        ...items.map((item) => {
                            const subtitle = itemSubtitle(entity.id, item);
                            return el(
                                "button",
                                {
                                    class: "issue-record-row",
                                    type: "button",
                                    title: `Abrir ${entity.label.toLowerCase()} en el editor`,
                                    onclick: () => openRecordFromIssues(entity.id, itemId(item), group.code),
                                },
                                el("span", {
                                    class: `status-dot ${item.reviewStatus}`,
                                    title: statusLabel(item.reviewStatus),
                                }),
                                el(
                                    "span",
                                    { class: "issue-record-main" },
                                    el("span", { class: "issue-record-title", text: itemTitle(item) }),
                                    subtitle ? el("span", { class: "issue-record-sub", text: subtitle }) : null,
                                ),
                                el("span", { class: "issue-record-action", text: "Abrir →" }),
                            );
                        }),
                    ),
                ),
            );
        }
        card.append(body);
        return card;
    }

    function renderIssuesOverview() {
        const pane = $("editorPane");
        pane.replaceChildren();
        const allGroups = collectIssueGroups();
        const totalOccurrences = allGroups.reduce((sum, group) => sum + group.items.length, 0);
        const groups = status.issueFilter === "all"
            ? allGroups
            : allGroups.filter((group) => group.code === status.issueFilter);
        const wrapper = el("div", { class: "issues-overview" });
        wrapper.append(
            el(
                "header",
                { class: "issues-overview-header" },
                el(
                    "div",
                    {},
                    el("span", { class: "eyebrow", text: "Vista agrupada" }),
                    el("h1", { text: "Incidencias" }),
                    el("p", {
                        class: "issues-overview-lead",
                        text: "Revisa los registros agrupados por incidencia. Pulsa cualquier registro para abrirlo y recorrer los demás con la misma incidencia.",
                    }),
                ),
                el(
                    "div",
                    { class: "issues-overview-stats" },
                    el("span", { class: "stat-pill needs-review" }, el("b", { text: allGroups.length }), " tipos"),
                    el("span", { class: "stat-pill needs-review" }, el("b", { text: totalOccurrences }), " casos"),
                ),
            ),
        );
        if (!groups.length) {
            wrapper.append(
                el(
                    "div",
                    { class: "issues-empty" },
                    el("p", {
                        class: "empty-note",
                        text: status.search.trim()
                            ? "No hay incidencias que coincidan con la búsqueda."
                            : "No hay incidencias que mostrar.",
                    }),
                ),
            );
            if (status.issueFilter !== "all") {
                wrapper.append(
                    el("button", {
                        class: "btn small ghost issues-back",
                        type: "button",
                        text: "← Ver todas las incidencias",
                        onclick: () => selectIssueFilter("all"),
                    }),
                );
            }
        } else {
            if (status.issueFilter !== "all") {
                wrapper.append(
                    el("button", {
                        class: "btn small ghost issues-back",
                        type: "button",
                        text: "← Ver todas las incidencias",
                        onclick: () => selectIssueFilter("all"),
                    }),
                );
            }
            wrapper.append(el("div", { class: "issue-group-list" }, ...groups.map(buildIssueGroupCard)));
        }
        pane.append(wrapper);
    }

    function jumpTo(entityType, id) {
        if (entityType === status.entityType && status.viewMode === "entities") {
            selectRecord(id);
            return;
        }
        if (!guardUnsaved()) return;
        status.viewMode = "entities";
        status.issueEditing = false;
        status.issueContext = null;
        status.issueFilter = "all";
        status.entityType = entityType;
        status.search = "";
        status.statusFilter = "all";
        $("searchInput").value = "";
        const item = findItem(entityType, id);
        if (!item) return;
        status.selectedId = id;
        status.draft = clone(item);
        resetTmdbState(status.draft.record);
        status.dirty = false;
        renderAll();
    }

    function buildIssueNavBar() {
        const code = status.issueContext || (status.issueFilter !== "all" ? status.issueFilter : null);
        if (!code) return null;
        const items = collectIssueGroupItems(code);
        const index = items.findIndex(
            (entry) => entry.entityType === status.entityType && itemId(entry.item) === status.selectedId,
        );
        const description = issueExplanation(code);
        const position = `${index >= 0 ? index + 1 : "—"} / ${items.length}`;
        const canNavigate = items.length > 1 || (items.length === 1 && index < 0);
        return el(
            "nav",
            { class: "issue-nav-bar", id: "issueNavBar", "aria-label": "Navegación dentro de la incidencia" },
            el("button", {
                class: "btn small ghost",
                type: "button",
                text: "← Volver a incidencias",
                onclick: () => returnToIssuesOverview(),
            }),
            el(
                "div",
                { class: "issue-nav-context" },
                el("span", { class: "issue-nav-label", text: "Incidencia" }),
                el("span", {
                    class: "issue-nav-description",
                    text: description,
                    title: `${description} · ${code}`,
                }),
                el("code", { class: "issue-nav-code", text: code, title: code }),
            ),
            el(
                "div",
                { class: "issue-nav-actions" },
                el("span", {
                    class: "issue-nav-position",
                    text: position,
                    title: `${items.length} registro${items.length === 1 ? "" : "s"} con esta incidencia`,
                }),
                el("button", {
                    class: "btn small",
                    type: "button",
                    text: "‹ Anterior",
                    title: "Registro anterior con esta incidencia",
                    disabled: !canNavigate,
                    onclick: () => selectAdjacentIssueRecord(-1),
                }),
                el("button", {
                    class: "btn small",
                    type: "button",
                    text: "Siguiente ›",
                    title: "Registro siguiente con esta incidencia",
                    disabled: !canNavigate,
                    onclick: () => selectAdjacentIssueRecord(1),
                }),
            ),
        );
    }

    function refreshIssueNavBar() {
        const current = $("issueNavBar");
        if (!current || !isIssueEditing()) return;
        const next = buildIssueNavBar();
        if (next) current.replaceWith(next);
    }

    function renderEditor() {
        const pane = $("editorPane");
        pane.replaceChildren();
        if (!status.draft) {
            pane.append(
                el(
                    "div",
                    { class: "empty-state" },
                    el("div", { class: "empty-icon", text: "↗" }),
                    el("h2", { text: "Selecciona un registro" }),
                    el("p", { text: "Elige un registro en la lista para revisar y editar sus datos." }),
                ),
            );
            return;
        }
        const entity = currentEntity();
        const record = status.draft.record;
        const title = itemTitle(status.draft);

        const statusSelect = el(
            "select",
            { class: "status-select", "aria-label": "Estado de revisión" },
            ...status.schema.statuses.map((entry) =>
                el("option", {
                    value: entry.id,
                    text: entry.label,
                    selected: entry.id === status.draft.reviewStatus,
                }),
            ),
        );
        statusSelect.addEventListener("change", () => {
            status.draft.reviewStatus = statusSelect.value;
            markDirty();
            renderEditor();
        });

        const headerMain = el(
            "div",
            { class: "editor-header-main" },
            el(
                "div",
                { class: "editor-heading" },
                el(
                    "div",
                    { class: "eyebrow" },
                    el("span", { text: entity.singular }),
                    el("span", { class: `status-badge ${status.draft.reviewStatus}`, text: statusLabel(status.draft.reviewStatus) }),
                    status.entityType === "people" && status.draft.record.identityPending
                        ? el("span", { class: "placeholder-badge", text: "Por definir" })
                        : null,
                ),
                el("h1", { text: title }),
                el("div", { class: "id-line", text: itemId(status.draft) }),
            ),
            el(
                "div",
                { class: "editor-actions" },
                statusSelect,
                isIssueEditing()
                    ? null
                    : el("button", {
                          class: "btn ghost",
                          type: "button",
                          text: "Siguiente pendiente →",
                          onclick: () => selectNextByStatus("needs-review"),
                      }),
                !isIssueEditing() && currentItems().some((item) => item.reviewStatus === "autoverified")
                    ? el("button", {
                          class: "btn ghost",
                          type: "button",
                          text: "Siguiente autoverificado →",
                          onclick: () => selectNextByStatus("autoverified"),
                      })
                    : null,
                el("button", {
                    class: "btn primary",
                    type: "button",
                    id: "saveButton",
                    text: "Guardar",
                    disabled: !status.dirty,
                    onclick: () => save(),
                }),
                el(
                    "div",
                    { class: "split-button" },
                    el("button", {
                        class: "btn accent",
                        type: "button",
                        text: "✓ Marcar y siguiente",
                        title: isIssueEditing()
                            ? "Marca como revisado y salta al siguiente con esta incidencia"
                            : "Marca como revisado y salta al siguiente de su grupo (pendiente o autoverificado)",
                        onclick: () => markReviewed({ advance: true }),
                    }),
                    el("button", {
                        class: "btn accent split-toggle",
                        type: "button",
                        text: "▾",
                        title: "Más opciones de revisión",
                        "aria-label": "Más opciones de revisión",
                        onclick: (event) => {
                            event.stopPropagation();
                            const menu = event.currentTarget.nextElementSibling;
                            menu.hidden = !menu.hidden;
                        },
                    }),
                    el(
                        "div",
                        { class: "split-menu", hidden: true },
                        el("button", {
                            type: "button",
                            text: "Marcar revisado y siguiente",
                            onclick: (event) => {
                                event.currentTarget.closest(".split-menu").hidden = true;
                                markReviewed({ advance: true });
                            },
                        }),
                        el("button", {
                            type: "button",
                            text: "Solo marcar revisado",
                            onclick: (event) => {
                                event.currentTarget.closest(".split-menu").hidden = true;
                                markReviewed({ advance: false });
                            },
                        }),
                    ),
                ),
            ),
        );

        const header = el(
            "header",
            { class: "editor-header" },
            isIssueEditing() ? buildIssueNavBar() : null,
            headerMain,
        );

        const formCard = el("section", { class: "card" });
        formCard.append(el("h2", { class: "card-title" }, el("span", { text: "Registro" }), el("span", { text: entity.singular })));
        const formGrid = el("div", { class: "form-grid" });
        for (const field of entity.fields) {
            formGrid.append(buildField(field, false));
        }
        formCard.append(formGrid);

        const leftColumn = el("div", { class: "editor-column" }, formCard);
        if (entity.metaFields && entity.metaFields.length) {
            const metaCard = el("section", { class: "card" });
            metaCard.append(el("h2", { class: "card-title" }, el("span", { text: "Datos verificados" })));
            const metaGrid = el("div", { class: "form-grid" });
            for (const field of entity.metaFields) {
                metaGrid.append(buildField(field, true));
            }
            metaCard.append(metaGrid);
            leftColumn.append(metaCard);
        }
        leftColumn.append(buildIssuesCard());

        const editorGrid = el(
            "div",
            { class: "editor-grid" },
            leftColumn,
            el("div", { class: "editor-column" }, buildContextCard()),
        );
        pane.append(header, editorGrid);
        updateSaveIndicator();
    }

    function renderAll() {
        renderTopStats();
        renderSidebar();
        if (status.viewMode === "issues" && !status.issueEditing) {
            renderIssuesOverview();
        } else {
            renderEditor();
        }
    }

    $("issuesTab").addEventListener("click", openIssuesView);

    async function init() {
        try {
            const schemaResponse = await fetch("/api/schema");
            if (!schemaResponse.ok) throw new Error("No se pudo cargar el esquema");
            status.schema = await schemaResponse.json();
            status.schemaEntities = Object.fromEntries(status.schema.entities.map((entity) => [entity.id, entity]));
            status.entityType = status.schema.entities[0].id;
            await refreshData();
        } catch (error) {
            $("editorPane").replaceChildren(
                el(
                    "div",
                    { class: "empty-state" },
                    el("h2", { text: "No se pudo iniciar la aplicación" }),
                    el("p", { text: error.message }),
                ),
            );
        }
    }

    $("importInput").addEventListener("change", (event) => {
        const file = event.target.files && event.target.files[0];
        importFile(file);
    });

    for (const id of ["exportJsonButton", "exportOdsButton"]) {
        $(id).addEventListener("click", (event) => {
            if (status.dirty && !window.confirm(
                "Hay cambios sin guardar. La exportación incluirá solo los cambios ya guardados. ¿Continuar?",
            )) {
                event.preventDefault();
            }
        });
    }

    $("searchInput").addEventListener("input", (event) => {
        status.search = event.target.value;
        if (status.viewMode === "issues") {
            renderIssueSidebar();
            if (status.issueEditing) {
                refreshIssueNavBar();
            } else {
                renderIssuesOverview();
            }
        } else {
            renderSidebar();
        }
    });

    document.addEventListener("click", (event) => {
        for (const menu of document.querySelectorAll(".split-menu:not([hidden])")) {
            const wrapper = menu.closest(".split-button");
            if (!wrapper || !wrapper.contains(event.target)) {
                menu.hidden = true;
            }
        }
    });

    document.addEventListener("keydown", (event) => {
        const target = event.target;
        const typing = target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
        if (event.key === "/" && !typing) {
            event.preventDefault();
            $("searchInput").focus();
            $("searchInput").select();
        }
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
            event.preventDefault();
            if (status.dirty) save();
        }
    });

    window.addEventListener("beforeunload", (event) => {
        if (status.dirty) {
            event.preventDefault();
            event.returnValue = "";
        }
    });

    init();
})();

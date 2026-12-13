(function () {
  "use strict";

  const STORAGE_KEYS = {
    token: "rg_access_token",
    authBase: "rg_auth_base",
    profileBase: "rg_profile_base",
    mockMode: "rg_mock_mode",
    mockProfiles: "rg_mock_profiles",
    mockResumes: "rg_mock_resumes",
  };

  const state = {
    token: localStorage.getItem(STORAGE_KEYS.token) || "",
    user: null,
    authBase: localStorage.getItem(STORAGE_KEYS.authBase) || "",
    profileBase: localStorage.getItem(STORAGE_KEYS.profileBase) || "",
    mockMode: localStorage.getItem(STORAGE_KEYS.mockMode) === "true",
    activePane: "profile",
    profile: createEmptyProfile(),
    resumes: [],
    currentPreview: null,
    pollTimer: null,
  };

  function createEmptyProfile() {
    return {
      full_name: "",
      title: "",
      email: "",
      phone: "",
      location: "",
      summary: "",
      experience: [],
      education: [],
      skills: [],
      links: [],
    };
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function el(id) {
    return document.getElementById(id);
  }

  function showToast(message, kind = "info") {
    const toast = el("toast");
    toast.textContent = message;
    toast.className = `toast ${kind}`;
  }

  function clearToast() {
    el("toast").className = "toast hidden";
  }

  function normalizeBaseUrl(raw) {
    return String(raw || "").trim().replace(/\/+$/, "");
  }

  function apiUrl(service, path) {
    const base = service === "auth" ? state.authBase : state.profileBase;
    return `${normalizeBaseUrl(base)}${path}`;
  }

  async function requestJson(url, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (options.token) {
      headers["Authorization"] = `Bearer ${options.token}`;
    }

    const response = await fetch(url, {
      method: options.method || "GET",
      headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });

    const text = await response.text();
    let payload = null;
    try {
      payload = text ? JSON.parse(text) : null;
    } catch {
      payload = { detail: text || `HTTP ${response.status}` };
    }

    if (!response.ok) {
      const msg = (payload && (payload.detail || payload.error || payload.message)) || `HTTP ${response.status}`;
      const err = new Error(msg);
      err.status = response.status;
      throw err;
    }
    return payload;
  }

  // --- Mock Profile & Generator implementation (active when mockMode=true) ---

  function readMockMap(key) {
    try {
      return JSON.parse(localStorage.getItem(key) || "{}");
    } catch {
      return {};
    }
  }

  function writeMockMap(key, map) {
    localStorage.setItem(key, JSON.stringify(map));
  }

  function mockKeyForUser() {
    return (state.user && (state.user.id || state.user.email)) || "anonymous";
  }

  function mockGetProfile() {
    const all = readMockMap(STORAGE_KEYS.mockProfiles);
    return all[mockKeyForUser()] || null;
  }

  function mockSaveProfile(profileData) {
    const all = readMockMap(STORAGE_KEYS.mockProfiles);
    const saved = Object.assign({}, profileData, {
      user_id: mockKeyForUser(),
      updated_at: new Date().toISOString(),
    });
    all[mockKeyForUser()] = saved;
    writeMockMap(STORAGE_KEYS.mockProfiles, all);
    return saved;
  }

  function renderResumeContent(profile, template, format) {
    const skills = Array.isArray(profile.skills) ? profile.skills : [];
    const exp = Array.isArray(profile.experience) ? profile.experience : [];
    const edu = Array.isArray(profile.education) ? profile.education : [];
    const links = Array.isArray(profile.links) ? profile.links : [];

    if (format === "markdown") {
      const lines = [
        `# ${profile.full_name || "Без имени"}`,
        `**${profile.title || "Специалист"}**`,
        "",
        `${[profile.email, profile.phone, profile.location].filter(Boolean).join(" · ")}`,
        "",
        "## О себе",
        profile.summary || "—",
        "",
        "## Навыки",
        skills.length ? skills.map((s) => `- ${s}`).join("\n") : "—",
        "",
        "## Опыт работы",
        exp.length
          ? exp.map((e) => `### ${e.role || ""} — ${e.company || ""} (${e.period || ""})\n${e.description || ""}`).join("\n\n")
          : "—",
        "",
        "## Образование",
        edu.length
          ? edu.map((ed) => `- **${ed.institution || ""}** — ${ed.degree || ""} (${ed.period || ""})`).join("\n")
          : "—",
        "",
        "## Ссылки",
        links.length ? links.map((l) => `- [${l.label || l.url}](${l.url})`).join("\n") : "—",
      ];
      return lines.join("\n");
    }

    const accent = template === "classic" ? "#1e293b" : template === "minimal" ? "#0f766e" : "#2563eb";
    return `<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>${escapeHtml(profile.full_name || "Резюме")}</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #111827; max-width: 780px; margin: 32px auto; padding: 0 24px; line-height: 1.55; }
  header { border-bottom: 3px solid ${accent}; padding-bottom: 14px; margin-bottom: 20px; }
  h1 { margin: 0; font-size: 28px; }
  .role { color: ${accent}; font-weight: 600; font-size: 17px; margin-top: 4px; }
  .contacts { color: #4b5563; font-size: 14px; margin-top: 8px; }
  h2 { color: ${accent}; font-size: 15px; text-transform: uppercase; letter-spacing: 0.05em; border-bottom: 1px solid #e5e7eb; padding-bottom: 4px; margin-top: 22px; }
  .item { margin-bottom: 12px; }
  .item-title { font-weight: 600; }
  .item-meta { color: #6b7280; font-size: 13px; }
  .skills { display: flex; flex-wrap: wrap; gap: 6px; padding: 0; list-style: none; }
  .skills li { background: #f3f4f6; padding: 4px 10px; border-radius: 999px; font-size: 13px; }
</style>
</head>
<body>
  <header>
    <h1>${escapeHtml(profile.full_name || "Без имени")}</h1>
    <div class="role">${escapeHtml(profile.title || "Специалист")}</div>
    <div class="contacts">${escapeHtml([profile.email, profile.phone, profile.location].filter(Boolean).join(" · "))}</div>
  </header>
  ${profile.summary ? `<section><h2>О себе</h2><p>${escapeHtml(profile.summary)}</p></section>` : ""}
  ${skills.length ? `<section><h2>Навыки</h2><ul class="skills">${skills.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul></section>` : ""}
  ${exp.length ? `<section><h2>Опыт работы</h2>${exp.map((e) => `<div class="item"><div class="item-title">${escapeHtml(e.role)} — ${escapeHtml(e.company)}</div><div class="item-meta">${escapeHtml(e.period)}</div><p>${escapeHtml(e.description)}</p></div>`).join("")}</section>` : ""}
  ${edu.length ? `<section><h2>Образование</h2>${edu.map((ed) => `<div class="item"><div class="item-title">${escapeHtml(ed.institution)}</div><div class="item-meta">${escapeHtml(ed.degree)} · ${escapeHtml(ed.period)}</div></div>`).join("")}</section>` : ""}
  ${links.length ? `<section><h2>Ссылки</h2><ul>${links.map((l) => `<li>${escapeHtml(l.label)}: ${escapeHtml(l.url)}</li>`).join("")}</ul></section>` : ""}
</body>
</html>`;
  }

  function mockGetResumes() {
    const all = readMockMap(STORAGE_KEYS.mockResumes);
    return all[mockKeyForUser()] || [];
  }

  function mockSaveResumes(items) {
    const all = readMockMap(STORAGE_KEYS.mockResumes);
    all[mockKeyForUser()] = items;
    writeMockMap(STORAGE_KEYS.mockResumes, all);
  }

  function mockCreateResume(template, format) {
    const id = (crypto && crypto.randomUUID) ? crypto.randomUUID() : `mock-${Date.now()}`;
    const now = new Date().toISOString();
    const profileSnapshot = readProfileForm();
    mockSaveProfile(profileSnapshot);

    const record = {
      resume_id: id,
      status: "queued",
      template,
      format,
      content: null,
      created_at: now,
      updated_at: now,
    };
    const list = [record, ...mockGetResumes()];
    mockSaveResumes(list);

    setTimeout(() => {
      const items = mockGetResumes();
      const target = items.find((r) => r.resume_id === id);
      if (target) {
        target.status = "processing";
        target.updated_at = new Date().toISOString();
        mockSaveResumes(items);
        if (state.mockMode && state.user) {
          state.resumes = items;
          renderResumesList();
        }
      }
    }, 500);

    setTimeout(() => {
      const items = mockGetResumes();
      const target = items.find((r) => r.resume_id === id);
      if (target) {
        target.status = "ready";
        target.content = renderResumeContent(profileSnapshot, template, format);
        target.updated_at = new Date().toISOString();
        mockSaveResumes(items);
        if (state.mockMode && state.user) {
          state.resumes = items;
          renderResumesList();
          showToast("Резюме готово к предпросмотру и скачиванию (мок-режим).", "success");
        }
      }
    }, 1200);

    return record;
  }

  // --- UI Rendering ---

  function updateStepper() {
    const steps = document.querySelectorAll(".step");
    steps.forEach((step) => {
      step.classList.remove("active", "done");
      const name = step.getAttribute("data-step");
      if (!state.user) {
        if (name === "auth") step.classList.add("active");
        return;
      }
      if (name === "auth") {
        step.classList.add("done");
      } else if (name === "profile") {
        step.classList.add(state.activePane === "profile" ? "active" : "done");
      } else if (name === "generate") {
        if (state.activePane === "generate") step.classList.add("active");
      }
    });
  }

  function renderAuthAndWorkspace() {
    const authSection = el("authSection");
    const workspaceSection = el("workspaceSection");
    const userControls = el("userControls");
    const modePill = el("modeIndicator");

    if (state.user) {
      authSection.classList.add("hidden");
      workspaceSection.classList.remove("hidden");
      userControls.classList.remove("hidden");
      el("userBadge").textContent = `${state.user.full_name} (${state.user.email})`;
    } else {
      authSection.classList.remove("hidden");
      workspaceSection.classList.add("hidden");
      userControls.classList.add("hidden");
    }

    modePill.textContent = state.mockMode ? "Режим: Мок profile/generator" : "Режим: Живой API (profile-service)";
    modePill.className = state.mockMode ? "mode-pill mock" : "mode-pill";

    el("profilePane").classList.toggle("hidden", state.activePane !== "profile");
    el("generatePane").classList.toggle("hidden", state.activePane !== "generate");
    el("navProfileBtn").className = state.activePane === "profile" ? "btn btn-primary btn-sm" : "btn btn-ghost btn-sm";
    el("navGenerateBtn").className = state.activePane === "generate" ? "btn btn-primary btn-sm" : "btn btn-ghost btn-sm";

    updateStepper();
  }

  function addExperienceRow(item = {}) {
    const box = document.createElement("div");
    box.className = "item-box exp-item";
    box.innerHTML = `
      <div class="item-box-head">
        <span>Опыт работы</span>
        <button type="button" class="btn btn-danger btn-sm remove-row-btn">Удалить</button>
      </div>
      <div class="grid-2">
        <label class="field"><span>Компания</span><input data-field="company" type="text" value="${escapeHtml(item.company || "")}" placeholder="Acme Corp"></label>
        <label class="field"><span>Должность</span><input data-field="role" type="text" value="${escapeHtml(item.role || "")}" placeholder="Python Developer"></label>
      </div>
      <label class="field"><span>Период</span><input data-field="period" type="text" value="${escapeHtml(item.period || "")}" placeholder="2024 — настоящее время"></label>
      <label class="field"><span>Описание обязанностей и достижений</span><textarea data-field="description" rows="2">${escapeHtml(item.description || "")}</textarea></label>
    `;
    box.querySelector(".remove-row-btn").addEventListener("click", () => box.remove());
    el("experienceList").appendChild(box);
  }

  function addEducationRow(item = {}) {
    const box = document.createElement("div");
    box.className = "item-box edu-item";
    box.innerHTML = `
      <div class="item-box-head">
        <span>Образование</span>
        <button type="button" class="btn btn-danger btn-sm remove-row-btn">Удалить</button>
      </div>
      <div class="grid-2">
        <label class="field"><span>Учебное заведение</span><input data-field="institution" type="text" value="${escapeHtml(item.institution || "")}" placeholder="ЧелГУ"></label>
        <label class="field"><span>Направление / степень</span><input data-field="degree" type="text" value="${escapeHtml(item.degree || "")}" placeholder="Магистратура, Прикладная информатика"></label>
      </div>
      <label class="field"><span>Период</span><input data-field="period" type="text" value="${escapeHtml(item.period || "")}" placeholder="2025 — 2027"></label>
    `;
    box.querySelector(".remove-row-btn").addEventListener("click", () => box.remove());
    el("educationList").appendChild(box);
  }

  function addLinkRow(item = {}) {
    const box = document.createElement("div");
    box.className = "item-box link-item";
    box.innerHTML = `
      <div class="item-box-head">
        <span>Ссылка</span>
        <button type="button" class="btn btn-danger btn-sm remove-row-btn">Удалить</button>
      </div>
      <div class="grid-2">
        <label class="field"><span>Название</span><input data-field="label" type="text" value="${escapeHtml(item.label || "")}" placeholder="GitHub"></label>
        <label class="field"><span>URL</span><input data-field="url" type="url" value="${escapeHtml(item.url || "")}" placeholder="https://github.com/username"></label>
      </div>
    `;
    box.querySelector(".remove-row-btn").addEventListener("click", () => box.remove());
    el("linksList").appendChild(box);
  }

  function populateProfileForm(profile) {
    const data = Object.assign(createEmptyProfile(), profile || {});
    if (!data.full_name && state.user) data.full_name = state.user.full_name || "";
    if (!data.email && state.user) data.email = state.user.email || "";

    el("pFullName").value = data.full_name || "";
    el("pTitle").value = data.title || "";
    el("pEmail").value = data.email || "";
    el("pPhone").value = data.phone || "";
    el("pLocation").value = data.location || "";
    el("pSummary").value = data.summary || "";
    el("pSkills").value = Array.isArray(data.skills) ? data.skills.join(", ") : "";

    el("experienceList").innerHTML = "";
    (data.experience || []).forEach(addExperienceRow);

    el("educationList").innerHTML = "";
    (data.education || []).forEach(addEducationRow);

    el("linksList").innerHTML = "";
    (data.links || []).forEach(addLinkRow);
  }

  function readProfileForm() {
    const collectRows = (selector, fields) =>
      Array.from(document.querySelectorAll(selector))
        .map((box) => {
          const obj = {};
          fields.forEach((f) => {
            const node = box.querySelector(`[data-field="${f}"]`);
            obj[f] = node ? node.value.trim() : "";
          });
          return obj;
        })
        .filter((obj) => Object.values(obj).some(Boolean));

    const skills = el("pSkills").value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);

    return {
      full_name: el("pFullName").value.trim(),
      title: el("pTitle").value.trim(),
      email: el("pEmail").value.trim(),
      phone: el("pPhone").value.trim(),
      location: el("pLocation").value.trim(),
      summary: el("pSummary").value.trim(),
      skills,
      experience: collectRows(".exp-item", ["company", "role", "period", "description"]),
      education: collectRows(".edu-item", ["institution", "degree", "period"]),
      links: collectRows(".link-item", ["label", "url"]),
    };
  }

  function renderResumesList() {
    const container = el("resumesList");
    if (!state.resumes.length) {
      container.innerHTML = `<p class="muted">Пока нет сгенерированных резюме. Выберите шаблон выше и нажмите «Сгенерировать резюме».</p>`;
      return;
    }

    container.innerHTML = state.resumes
      .map((item) => {
        const safeId = escapeHtml(item.resume_id);
        const safeStatus = escapeHtml(item.status || "queued");
        const badgeClass =
          item.status === "ready"
            ? "status-ready"
            : item.status === "failed"
            ? "status-failed"
            : "status-processing";
        const actions =
          item.status === "ready"
            ? `<button type="button" class="btn btn-secondary btn-sm" data-action="preview" data-id="${safeId}">Предпросмотр</button>
               <button type="button" class="btn btn-primary btn-sm" data-action="download" data-id="${safeId}">Скачать</button>`
            : "";

        return `
          <div class="resume-row">
            <div>
              <div><strong>${escapeHtml(item.template || "modern")}</strong> · ${escapeHtml((item.format || "html").toUpperCase())}</div>
              <div class="muted">ID: <code>${safeId}</code> · ${escapeHtml(item.created_at || "")}</div>
            </div>
            <div class="btn-row">
              <span class="status-badge ${badgeClass}">${safeStatus}</span>
              ${actions}
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll("button[data-action]").forEach((btn) => {
      const id = btn.getAttribute("data-id");
      const action = btn.getAttribute("data-action");
      btn.addEventListener("click", () => {
        if (action === "preview") openResumePreview(id);
        if (action === "download") downloadResume(id);
      });
    });
  }

  function showPreview(resume) {
    state.currentPreview = resume;
    el("previewCard").classList.remove("hidden");
    el("previewTitle").textContent = `Предпросмотр (${resume.template || "modern"} · ${(resume.format || "html").toUpperCase()})`;

    const iframe = el("previewIframe");
    const pre = el("previewMarkdown");
    if ((resume.format || "html") === "markdown") {
      iframe.classList.add("hidden");
      pre.classList.remove("hidden");
      pre.textContent = resume.content || "";
    } else {
      pre.classList.add("hidden");
      iframe.classList.remove("hidden");
      iframe.srcdoc = resume.content || "<p>Пустой документ</p>";
    }
  }

  // --- API Actions ---

  async function restoreSession() {
    if (!state.token) {
      renderAuthAndWorkspace();
      return;
    }
    try {
      const user = await requestJson(apiUrl("auth", "/api/v1/auth/me"), {
        token: state.token,
      });
      state.user = user;
      renderAuthAndWorkspace();
      await loadProfile();
      await loadResumes();
    } catch {
      state.token = "";
      state.user = null;
      localStorage.removeItem(STORAGE_KEYS.token);
      renderAuthAndWorkspace();
    }
  }

  async function handleAuthSuccess(tokenResp, msg) {
    state.token = tokenResp.access_token;
    state.user = tokenResp.user;
    localStorage.setItem(STORAGE_KEYS.token, state.token);
    state.activePane = "profile";
    renderAuthAndWorkspace();
    showToast(msg, "success");
    await loadProfile();
    await loadResumes();
  }

  async function loadProfile() {
    if (state.mockMode) {
      const saved = mockGetProfile();
      state.profile = saved || createEmptyProfile();
      populateProfileForm(state.profile);
      return;
    }
    try {
      const data = await requestJson(apiUrl("profile", "/api/v1/profile"), {
        token: state.token,
      });
      state.profile = data;
      populateProfileForm(data);
    } catch (err) {
      if (err.status === 404) {
        state.profile = createEmptyProfile();
        populateProfileForm(state.profile);
      } else {
        populateProfileForm(state.profile);
        showToast(
          `Не удалось загрузить анкету из profile-service (${err.message}). Можно включить «Мок profile/generator» в настройках API.`,
          "info"
        );
      }
    }
  }

  async function saveProfile(goNext = false) {
    const payload = readProfileForm();
    if (state.mockMode) {
      state.profile = mockSaveProfile(payload);
      showToast("Анкета сохранена (мок-режим).", "success");
      if (goNext) {
        state.activePane = "generate";
        renderAuthAndWorkspace();
      }
      return;
    }
    try {
      const saved = await requestJson(apiUrl("profile", "/api/v1/profile"), {
        method: "PUT",
        token: state.token,
        body: payload,
      });
      state.profile = saved;
      showToast("Анкета успешно сохранена в profile-service.", "success");
      if (goNext) {
        state.activePane = "generate";
        renderAuthAndWorkspace();
      }
    } catch (err) {
      showToast(`Ошибка сохранения анкеты: ${err.message}`, "error");
    }
  }

  async function loadResumes() {
    if (state.mockMode) {
      state.resumes = mockGetResumes();
      renderResumesList();
      return;
    }
    try {
      const data = await requestJson(apiUrl("profile", "/api/v1/resumes"), {
        token: state.token,
      });
      state.resumes = Array.isArray(data && data.items) ? data.items : [];
      renderResumesList();
      schedulePollingIfNeeded();
    } catch {
      state.resumes = [];
      renderResumesList();
    }
  }

  function schedulePollingIfNeeded() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.mockMode || !state.user) return;
    const hasPending = state.resumes.some((r) => r.status === "queued" || r.status === "processing");
    if (hasPending) {
      state.pollTimer = setTimeout(() => {
        loadResumes();
      }, 2000);
    }
  }

  async function generateResume(template, format) {
    if (state.mockMode) {
      mockCreateResume(template, format);
      state.resumes = mockGetResumes();
      renderResumesList();
      showToast("Задача генерации поставлена в очередь (мок Kafka).", "info");
      return;
    }
    try {
      const created = await requestJson(apiUrl("profile", "/api/v1/resumes/generate"), {
        method: "POST",
        token: state.token,
        body: { template, format },
      });
      showToast(`Задача генерации отправлена (ID: ${created.resume_id}).`, "success");
      await loadResumes();
    } catch (err) {
      showToast(`Ошибка запуска генерации: ${err.message}`, "error");
    }
  }

  async function openResumePreview(resumeId) {
    if (state.mockMode) {
      const found = mockGetResumes().find((r) => r.resume_id === resumeId);
      if (found) showPreview(found);
      return;
    }
    try {
      const detail = await requestJson(apiUrl("profile", `/api/v1/resumes/${encodeURIComponent(resumeId)}`), {
        token: state.token,
      });
      showPreview(detail);
    } catch (err) {
      showToast(`Не удалось загрузить предпросмотр: ${err.message}`, "error");
    }
  }

  async function downloadResume(resumeId) {
    if (state.mockMode) {
      const found = mockGetResumes().find((r) => r.resume_id === resumeId);
      if (!found || !found.content) return;
      const ext = found.format === "markdown" ? "md" : "html";
      const mime = found.format === "markdown" ? "text/markdown;charset=utf-8" : "text/html;charset=utf-8";
      triggerBlobDownload(new Blob([found.content], { type: mime }), `resume-${resumeId}.${ext}`);
      return;
    }
    try {
      const response = await fetch(
        apiUrl("profile", `/api/v1/resumes/${encodeURIComponent(resumeId)}/download`),
        { headers: { Authorization: `Bearer ${state.token}` } }
      );
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const blob = await response.blob();
      const found = state.resumes.find((r) => r.resume_id === resumeId);
      const ext = found && found.format === "markdown" ? "md" : "html";
      triggerBlobDownload(blob, `resume-${resumeId}.${ext}`);
    } catch (err) {
      showToast(`Ошибка скачивания: ${err.message}`, "error");
    }
  }

  function triggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  function printCurrentPreview() {
    if (!state.currentPreview) return;
    const win = window.open("", "_blank", "noopener,noreferrer");
    if (!win) {
      showToast("Разрешите всплывающие окна для печати PDF.", "info");
      return;
    }
    if ((state.currentPreview.format || "html") === "markdown") {
      win.document.write(`<pre style="font-family:monospace;white-space:pre-wrap;">${escapeHtml(state.currentPreview.content || "")}</pre>`);
    } else {
      win.document.write(state.currentPreview.content || "");
    }
    win.document.close();
    win.focus();
    win.print();
  }

  // --- Event wiring ---

  function initEvents() {
    el("authBaseInput").value = state.authBase;
    el("profileBaseInput").value = state.profileBase;
    el("mockModeCheckbox").checked = state.mockMode;

    el("toggleSettingsBtn").addEventListener("click", () => {
      el("settingsPanel").classList.toggle("hidden");
    });

    el("saveSettingsBtn").addEventListener("click", () => {
      state.authBase = normalizeBaseUrl(el("authBaseInput").value);
      state.profileBase = normalizeBaseUrl(el("profileBaseInput").value);
      state.mockMode = Boolean(el("mockModeCheckbox").checked);
      localStorage.setItem(STORAGE_KEYS.authBase, state.authBase);
      localStorage.setItem(STORAGE_KEYS.profileBase, state.profileBase);
      localStorage.setItem(STORAGE_KEYS.mockMode, String(state.mockMode));
      el("settingsPanel").classList.add("hidden");
      renderAuthAndWorkspace();
      showToast("Настройки API сохранены.", "success");
      if (state.user) {
        loadProfile();
        loadResumes();
      }
    });

    el("tabLogin").addEventListener("click", () => {
      el("tabLogin").classList.add("active");
      el("tabRegister").classList.remove("active");
      el("loginForm").classList.remove("hidden");
      el("registerForm").classList.add("hidden");
      clearToast();
    });

    el("tabRegister").addEventListener("click", () => {
      el("tabRegister").classList.add("active");
      el("tabLogin").classList.remove("active");
      el("registerForm").classList.remove("hidden");
      el("loginForm").classList.add("hidden");
      clearToast();
    });

    el("loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await requestJson(apiUrl("auth", "/api/v1/auth/login"), {
          method: "POST",
          body: {
            email: el("loginEmail").value.trim(),
            password: el("loginPassword").value,
          },
        });
        await handleAuthSuccess(res, "Вы успешно вошли в систему.");
      } catch (err) {
        showToast(`Ошибка входа: ${err.message}`, "error");
      }
    });

    el("registerForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await requestJson(apiUrl("auth", "/api/v1/auth/register"), {
          method: "POST",
          body: {
            full_name: el("regName").value.trim(),
            email: el("regEmail").value.trim(),
            password: el("regPassword").value,
          },
        });
        await handleAuthSuccess(res, "Аккаунт создан и выполнен вход.");
      } catch (err) {
        showToast(`Ошибка регистрации: ${err.message}`, "error");
      }
    });

    el("verifyJwtBtn").addEventListener("click", async () => {
      try {
        const res = await requestJson(apiUrl("auth", "/api/v1/auth/verify"), {
          method: "POST",
          token: state.token,
          body: { token: state.token },
        });
        showToast(`JWT валиден (user_id: ${res.user_id}, role: ${res.role}).`, "success");
      } catch (err) {
        showToast(`Проверка JWT не пройдена: ${err.message}`, "error");
      }
    });

    el("logoutBtn").addEventListener("click", () => {
      if (state.pollTimer) clearTimeout(state.pollTimer);
      state.token = "";
      state.user = null;
      state.resumes = [];
      state.currentPreview = null;
      el("previewCard").classList.add("hidden");
      localStorage.removeItem(STORAGE_KEYS.token);
      renderAuthAndWorkspace();
      showToast("Вы вышли из системы.", "info");
    });

    el("navProfileBtn").addEventListener("click", () => {
      state.activePane = "profile";
      renderAuthAndWorkspace();
    });

    el("navGenerateBtn").addEventListener("click", () => {
      state.activePane = "generate";
      renderAuthAndWorkspace();
      loadResumes();
    });

    el("addExpBtn").addEventListener("click", () => addExperienceRow());
    el("addEduBtn").addEventListener("click", () => addEducationRow());
    el("addLinkBtn").addEventListener("click", () => addLinkRow());

    el("fillSampleBtn").addEventListener("click", () => {
      populateProfileForm({
        full_name: (state.user && state.user.full_name) || "Иван Петров",
        title: "Backend Engineer (Python / Kubernetes)",
        email: (state.user && state.user.email) || "ivan@example.com",
        phone: "+7 900 123-45-67",
        location: "Челябинск",
        summary: "Разрабатываю отказоустойчивые микросервисы на Python, Kafka и PostgreSQL, настраиваю CI/CD и GitOps в Kubernetes.",
        skills: ["Python", "FastAPI", "PostgreSQL", "Kafka", "Docker", "Kubernetes", "Helm", "ArgoCD"],
        experience: [
          {
            company: "CloudTech",
            role: "Python Backend Developer",
            period: "2024 — настоящее время",
            description: "Проектирование REST API, интеграция с брокером Kafka, настройка liveness/readiness проб и мониторинга.",
          },
        ],
        education: [
          {
            institution: "ЧелГУ",
            degree: "Магистратура, МИТ-201",
            period: "2025 — 2027",
          },
        ],
        links: [
          { label: "GitHub", url: "https://github.com/CSU-2026-2/resume-generator" },
        ],
      });
      showToast("Анкета заполнена демонстрационными данными.", "info");
    });

    el("profileForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      await saveProfile(false);
    });

    el("saveAndNextBtn").addEventListener("click", async () => {
      if (!el("profileForm").reportValidity()) return;
      await saveProfile(true);
    });

    el("generateForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      await generateResume(el("genTemplate").value, el("genFormat").value);
    });

    el("refreshResumesBtn").addEventListener("click", () => loadResumes());
    el("downloadPreviewBtn").addEventListener("click", () => {
      if (state.currentPreview) downloadResume(state.currentPreview.resume_id);
    });
    el("printPreviewBtn").addEventListener("click", () => printCurrentPreview());
    el("closePreviewBtn").addEventListener("click", () => el("previewCard").classList.add("hidden"));
  }

  document.addEventListener("DOMContentLoaded", () => {
    initEvents();
    restoreSession();
  });
})();

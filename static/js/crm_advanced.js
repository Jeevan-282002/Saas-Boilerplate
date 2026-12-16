/* SaaSForge CRM — Prompt 8: CSV Import Wizard, Reports Charts, Custom Fields Builder, Stages Config, Team, Billing & Audit */

let currentImportEntity = 'contacts';

// ==================== CSV IMPORT WIZARD ====================
function openImportModal(entity) {
  currentImportEntity = entity;
  document.getElementById('csvImportTitle').innerText =
    entity === 'leads' ? 'Import Leads from CSV' : 'Import Contacts from CSV';
  const expectedCols = entity === 'leads'
    ? 'first_name, last_name, email, phone, company_name, job_title, source, status, score'
    : 'first_name, last_name, email, phone, company, job_title, lifecycle_stage, lead_source';
  document.getElementById('csvImportBody').innerHTML = `
    <p class="text-slate-600">Expected columns (header row required): <code class="bg-slate-100 px-1.5 py-0.5 rounded text-[11px]">${expectedCols}</code></p>
    <div>
      <label class="block text-xs font-semibold text-slate-600 mb-1">Upload .csv File</label>
      <input type="file" id="csvFileInput" accept=".csv,text/csv" class="w-full text-xs border border-slate-300 rounded-lg p-2 bg-slate-50">
    </div>
    <div>
      <label class="block text-xs font-semibold text-slate-600 mb-1">Or Paste CSV Text</label>
      <textarea id="csvRawInput" rows="4" placeholder="first_name,last_name,email,company&#10;Ada,Lovelace,ada@example.com,Analytical Ltd" class="w-full px-3 py-2 border border-slate-300 rounded-lg font-mono text-[11px]"></textarea>
    </div>
    <div id="csvImportSummary" class="hidden p-3 rounded-xl border border-slate-200 bg-slate-50 space-y-2"></div>
    <div class="flex justify-end space-x-2 pt-2">
      <button type="button" onclick="closeModal('csvImportModal')" class="px-4 py-2 border rounded-lg text-xs text-slate-600">Close</button>
      <button type="button" onclick="runCsvImport(true)" class="px-4 py-2 bg-slate-800 text-white font-semibold rounded-lg text-xs hover:bg-slate-900">Validate (Dry Run)</button>
      <button type="button" onclick="runCsvImport(false)" class="px-4 py-2 bg-brand-600 text-white font-semibold rounded-lg text-xs hover:bg-brand-700">Run Import</button>
    </div>`;
  openModal('csvImportModal');
}

async function runCsvImport(dryRun) {
  const fileInput = document.getElementById('csvFileInput');
  const rawText = (document.getElementById('csvRawInput').value || '').trim();
  const summaryEl = document.getElementById('csvImportSummary');

  let body;
  if (fileInput && fileInput.files && fileInput.files.length > 0) {
    body = new FormData();
    body.append('file', fileInput.files[0]);
  } else if (rawText) {
    body = { csv_content: rawText };
  } else {
    showToast('Select a CSV file or paste CSV content first.', 'warning');
    return;
  }

  try {
    const res = await apiRequest(
      `/api/crm/import/${currentImportEntity}/?dry_run=${dryRun ? 'true' : 'false'}`,
      'POST',
      body
    );
    summaryEl.classList.remove('hidden');
    const errs = res.errors || [];
    summaryEl.innerHTML = `
      <div class="flex items-center justify-between font-semibold">
        <span>${dryRun ? 'Dry-Run Validation Result' : 'Import Complete'}</span>
        <span class="text-emerald-700">${res.created} ${dryRun ? 'valid' : 'created'} · ${res.skipped} skipped · ${errs.length} errors</span>
      </div>
      ${errs.length > 0 ? `<ul class="text-[11px] text-rose-600 list-disc pl-4 max-h-28 overflow-y-auto">${errs.map((e) => `<li>Row ${e.row}: ${escapeHtml(e.error)}</li>`).join('')}</ul>` : ''}`;
    if (!dryRun) {
      showToast(`Imported ${res.created} ${currentImportEntity}.`, 'success');
      if (currentImportEntity === 'leads') await loadLeads(1);
      else await loadContacts(1);
    }
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== REPORTS & ANALYTICS ====================
async function loadReportsView() {
  const root = document.getElementById('reportsDynamicRoot');
  if (!root.dataset.initialized) {
    root.dataset.initialized = '1';
    root.className = 'space-y-6';
    root.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 class="text-2xl font-extrabold text-slate-900">Reports &amp; Sales Analytics</h1>
          <p class="text-xs text-slate-500">Revenue trends, lead attribution funnel, and team leaderboard.</p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <input type="date" id="reportDateFrom" onchange="fetchAndRenderReports()" class="px-3 py-1.5 bg-white border border-slate-300 rounded-xl text-xs">
          <input type="date" id="reportDateTo" onchange="fetchAndRenderReports()" class="px-3 py-1.5 bg-white border border-slate-300 rounded-xl text-xs">
          <select id="reportOwnerFilter" onchange="fetchAndRenderReports()" class="px-3 py-1.5 bg-white border border-slate-300 rounded-xl text-xs"></select>
        </div>
      </div>
      <div id="reportsMetricsBody" class="space-y-6"></div>`;
    populateAssigneeSelects();
  }
  await fetchAndRenderReports();
}

async function fetchAndRenderReports() {
  const container = document.getElementById('reportsMetricsBody');
  container.innerHTML = '<div class="bg-white p-8 rounded-2xl border border-slate-200 text-center text-xs text-slate-400">Calculating analytics...</div>';
  const df = document.getElementById('reportDateFrom')?.value || '';
  const dt = document.getElementById('reportDateTo')?.value || '';
  const oid = document.getElementById('reportOwnerFilter')?.value || '';
  const params = new URLSearchParams();
  if (df) params.append('date_from', df);
  if (dt) params.append('date_to', dt);
  if (oid) params.append('owner_id', oid);
  const qs = params.toString() ? `?${params.toString()}` : '';
  const cur = (CRMState.crmSettings && CRMState.crmSettings.default_currency) || 'USD';

  try {
    const data = await apiRequest(`/api/crm/reports/${qs}`);
    const rev = data.revenue_by_month || [];
    const maxRev = Math.max(1, ...rev.map((r) => Number(r.won_revenue || 0)));
    const sources = data.leads_by_source || [];
    const team = data.team_performance || [];
    const stages = data.deals_by_stage || [];

    container.innerHTML = `
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
          <h3 class="text-sm font-bold text-slate-900">Won Revenue by Month</h3>
          ${rev.length === 0 ? '<p class="text-xs text-slate-400 py-6 text-center">No closed-won deals in range.</p>' : rev.map((r) => {
            const w = Math.max(5, Math.round((Number(r.won_revenue) / maxRev) * 100));
            return `<div class="space-y-1">
              <div class="flex justify-between text-xs"><span class="font-semibold text-slate-700">${escapeHtml(r.month)} (${r.deal_count} deals)</span><span class="font-bold text-emerald-700">${formatMoney(r.won_revenue, cur)}</span></div>
              <div class="w-full bg-slate-100 h-2.5 rounded-full overflow-hidden"><div class="bg-emerald-500 h-2.5 rounded-full" style="width:${w}%"></div></div>
            </div>`;
          }).join('')}
        </div>

        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
          <h3 class="text-sm font-bold text-slate-900">Deals by Stage</h3>
          ${stages.length === 0 ? '<p class="text-xs text-slate-400">No stage data.</p>' : `<div class="grid grid-cols-2 sm:grid-cols-3 gap-3">${stages.map((s) => `
            <div class="p-3 rounded-xl border border-slate-200 bg-slate-50">
              <p class="text-[11px] font-bold uppercase text-slate-500 truncate">${escapeHtml(s.stage)}</p>
              <p class="text-base font-extrabold text-slate-900 mt-0.5">${formatMoney(s.total_value, cur)}</p>
              <p class="text-[11px] text-slate-400">${s.count} deals</p>
            </div>`).join('')}</div>`}
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-white rounded-2xl border border-slate-200 overflow-x-auto shadow-2xs">
          <div class="px-5 py-3.5 border-b border-slate-200"><h3 class="text-sm font-bold text-slate-900">Lead Source Attribution</h3></div>
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-500 uppercase font-bold"><tr><th class="px-4 py-2.5">Source</th><th class="px-4 py-2.5">Leads</th><th class="px-4 py-2.5">Converted</th><th class="px-4 py-2.5">Conv %</th><th class="px-4 py-2.5">Avg Score</th></tr></thead>
            <tbody class="divide-y divide-slate-100">
              ${sources.length === 0 ? '<tr><td colspan="5" class="px-4 py-6 text-center text-slate-400">No lead data.</td></tr>' : sources.map((s) => `
                <tr><td class="px-4 py-2.5 font-semibold capitalize">${escapeHtml(s.source)}</td><td class="px-4 py-2.5">${s.total}</td><td class="px-4 py-2.5">${s.converted}</td><td class="px-4 py-2.5 font-bold text-emerald-700">${s.conversion_rate}%</td><td class="px-4 py-2.5">${s.avg_score}</td></tr>`).join('')}
            </tbody>
          </table>
        </div>

        <div class="bg-white rounded-2xl border border-slate-200 overflow-x-auto shadow-2xs">
          <div class="px-5 py-3.5 border-b border-slate-200"><h3 class="text-sm font-bold text-slate-900">Team Leaderboard</h3></div>
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-500 uppercase font-bold"><tr><th class="px-4 py-2.5">Rep</th><th class="px-4 py-2.5">Won Deals</th><th class="px-4 py-2.5">Won Value</th><th class="px-4 py-2.5">Open Value</th><th class="px-4 py-2.5">Activities</th></tr></thead>
            <tbody class="divide-y divide-slate-100">
              ${team.length === 0 ? '<tr><td colspan="5" class="px-4 py-6 text-center text-slate-400">No rep activity yet.</td></tr>' : team.map((t) => `
                <tr><td class="px-4 py-2.5 font-semibold">${escapeHtml(t.user.full_name || t.user.username)}</td><td class="px-4 py-2.5">${t.won_deals}</td><td class="px-4 py-2.5 font-bold text-emerald-700">${formatMoney(t.won_value, cur)}</td><td class="px-4 py-2.5">${formatMoney(t.open_value, cur)}</td><td class="px-4 py-2.5">${t.completed_activities}</td></tr>`).join('')}
            </tbody>
          </table>
        </div>
      </div>`;
  } catch (err) {
    container.innerHTML = `<div class="bg-white p-6 rounded-2xl border border-rose-200 text-xs text-rose-600">${escapeHtml(err.message)}</div>`;
  }
}

// ==================== TEAM & RBAC ====================
async function loadTeamView() {
  const root = document.getElementById('teamDynamicRoot');
  root.className = 'space-y-6';
  try {
    const [membersData, invitesData] = await Promise.all([
      apiRequest('/api/members/'),
      isAdminOrOwner() ? apiRequest('/api/invitations/').catch(() => []) : Promise.resolve([]),
    ]);
    const members = membersData.results || membersData || [];
    const invites = invitesData.results || invitesData || [];
    CRMState.members = members;
    populateAssigneeSelects();
    const admin = isAdminOrOwner();

    root.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 class="text-2xl font-extrabold text-slate-900">Team &amp; Role-Based Access</h1>
          <p class="text-xs text-slate-500">Manage organization members, invitations, and CRM permissions.</p>
        </div>
      </div>
      ${admin ? `
        <form onsubmit="handleInviteCrmMember(event)" class="bg-white p-4 rounded-2xl border border-slate-200 flex flex-wrap items-end gap-3">
          <div class="flex-1 min-w-[200px]"><label class="block text-xs font-semibold text-slate-500 mb-1">Invite Email</label><input type="email" id="crmInviteEmail" required placeholder="teammate@company.com" class="w-full px-3 py-2 border rounded-xl text-xs"></div>
          <div><label class="block text-xs font-semibold text-slate-500 mb-1">Role</label><select id="crmInviteRole" class="px-3 py-2 border rounded-xl text-xs"><option value="member">Member (Read/Write)</option><option value="admin">Admin (Full Config)</option><option value="viewer">Viewer (Read-Only)</option></select></div>
          <button type="submit" class="px-4 py-2 bg-brand-600 text-white text-xs font-semibold rounded-xl hover:bg-brand-700">Send Invitation</button>
        </form>` : ''}
      <div class="bg-white rounded-2xl border border-slate-200 overflow-x-auto shadow-2xs">
        <table class="w-full text-left text-xs">
          <thead class="bg-slate-50 text-slate-500 uppercase font-bold border-b border-slate-200"><tr><th class="px-5 py-3">Member</th><th class="px-5 py-3">Email</th><th class="px-5 py-3">Role</th><th class="px-5 py-3">Joined</th><th class="px-5 py-3 text-right">Actions</th></tr></thead>
          <tbody class="divide-y divide-slate-100">
            ${members.map((m) => `
              <tr>
                <td class="px-5 py-3 font-semibold text-slate-900">${escapeHtml(m.user.username)}</td>
                <td class="px-5 py-3 text-slate-600">${escapeHtml(m.user.email || '—')}</td>
                <td class="px-5 py-3">
                  ${admin && m.role !== 'owner' ? `<select onchange="changeCrmMemberRole(${m.id}, this.value)" class="border rounded-lg px-2 py-1 text-xs">
                    <option value="admin" ${m.role === 'admin' ? 'selected' : ''}>ADMIN</option>
                    <option value="member" ${m.role === 'member' ? 'selected' : ''}>MEMBER</option>
                    <option value="viewer" ${m.role === 'viewer' ? 'selected' : ''}>VIEWER</option>
                  </select>` : `<span class="font-bold uppercase px-2 py-0.5 rounded bg-slate-100">${escapeHtml(m.role)}</span>`}
                </td>
                <td class="px-5 py-3 text-slate-400">${formatDate(m.created_at)}</td>
                <td class="px-5 py-3 text-right">
                  ${admin && m.role !== 'owner' ? `<button onclick="removeCrmMember(${m.id})" class="text-rose-600 hover:underline">Remove</button>` : ''}
                </td>
              </tr>`).join('')}
          </tbody>
        </table>
      </div>
      ${admin ? `
        <div class="bg-white p-5 rounded-2xl border border-slate-200 space-y-2">
          <h3 class="text-xs font-bold uppercase text-slate-400">Pending Invitations</h3>
          ${invites.length === 0 ? '<p class="text-xs text-slate-400">No pending invitations.</p>' : invites.map((inv) => `
            <div class="flex flex-wrap items-center justify-between gap-2 p-2.5 rounded-xl bg-slate-50 border border-slate-200 text-xs">
              <span><strong>${escapeHtml(inv.email)}</strong> · ${escapeHtml(inv.role)} · ${escapeHtml(inv.status)}</span>
              ${inv.status === 'pending' ? `<button onclick="revokeCrmInvite(${inv.id})" class="text-rose-600 font-semibold hover:underline">Revoke</button>` : ''}
            </div>`).join('')}
        </div>` : ''}`;
  } catch (err) {
    root.innerHTML = `<div class="bg-white p-6 rounded-2xl border text-xs text-rose-600">${escapeHtml(err.message)}</div>`;
  }
}

async function handleInviteCrmMember(e) {
  e.preventDefault();
  const email = document.getElementById('crmInviteEmail').value.trim();
  const role = document.getElementById('crmInviteRole').value;
  try {
    const res = await apiRequest('/api/invitations/', 'POST', { email, role });
    showToast(`Invitation sent (${res.token ? 'Token: ' + res.token : email}).`, 'success');
    await loadTeamView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function changeCrmMemberRole(memberId, role) {
  try {
    await apiRequest(`/api/members/${memberId}/`, 'PATCH', { role });
    showToast('Role updated.', 'success');
    await loadTeamView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function removeCrmMember(memberId) {
  if (!confirm('Remove this member from the organization?')) return;
  try {
    await apiRequest(`/api/members/${memberId}/`, 'DELETE');
    showToast('Member removed.', 'info');
    await loadTeamView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function revokeCrmInvite(inviteId) {
  try {
    await apiRequest(`/api/invitations/${inviteId}/revoke/`, 'POST', {});
    showToast('Invitation revoked.', 'info');
    await loadTeamView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== PLANS & BILLING ====================
async function loadBillingView() {
  const root = document.getElementById('billingDynamicRoot');
  root.className = 'space-y-6';
  try {
    const [plansRes, subRes, usageRes] = await Promise.all([
      apiRequest('/api/plans/'),
      apiRequest('/api/subscription/'),
      apiRequest('/api/subscription/usage/'),
    ]);
    const plans = plansRes.results || plansRes || [];
    const activeCode = subRes.plan ? subRes.plan.code : 'free';
    const admin = isAdminOrOwner();
    const usageEntries = Object.entries(usageRes || {});

    root.innerHTML = `
      <div>
        <h1 class="text-2xl font-extrabold text-slate-900">Subscription Plan &amp; CRM Quotas</h1>
        <p class="text-xs text-slate-500">Current plan: <strong class="uppercase text-brand-700">${escapeHtml(activeCode)}</strong> (${escapeHtml(subRes.status || 'active')})</p>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
        ${usageEntries.map(([key, info]) => {
          const used = info && typeof info === 'object' ? (info.used ?? 0) : 0;
          const lim = info && typeof info === 'object' ? info.limit : null;
          return `<div class="bg-white p-3.5 rounded-2xl border border-slate-200">
            <p class="text-[11px] font-bold uppercase text-slate-400">${escapeHtml(key)}</p>
            <p class="text-lg font-extrabold text-slate-900 mt-0.5">${used} <span class="text-xs font-normal text-slate-400">/ ${lim === null ? 'Unlimited' : lim}</span></p>
          </div>`;
        }).join('')}
      </div>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-5">
        ${plans.map((p) => {
          const current = p.code === activeCode;
          return `<div class="bg-white p-6 rounded-2xl border-2 ${current ? 'border-brand-600 ring-2 ring-brand-100' : 'border-slate-200'} flex flex-col justify-between">
            <div>
              <span class="text-xs font-bold uppercase text-slate-500">${escapeHtml(p.name)}</span>
              <div class="text-3xl font-extrabold text-slate-900 mt-2">$${escapeHtml(p.price)} <span class="text-xs font-normal text-slate-400">/${escapeHtml(p.billing_interval)}</span></div>
              <p class="text-xs text-slate-500 mt-2">${escapeHtml(p.description || '')}</p>
            </div>
            <button ${current || !admin ? 'disabled' : ''} onclick="handleChangeCrmPlan('${escapeHtml(p.code)}')"
              class="mt-6 w-full py-2.5 rounded-xl text-xs font-bold ${current ? 'bg-slate-200 text-slate-500 cursor-not-allowed' : (admin ? 'bg-brand-600 text-white hover:bg-brand-700' : 'bg-slate-100 text-slate-400 cursor-not-allowed')}">
              ${current ? 'Active Plan' : (admin ? `Switch to ${escapeHtml(p.name)}` : 'Admin Access Required')}
            </button>
          </div>`;
        }).join('')}
      </div>`;
  } catch (err) {
    root.innerHTML = `<div class="bg-white p-6 rounded-2xl border text-xs text-rose-600">${escapeHtml(err.message)}</div>`;
  }
}

async function handleChangeCrmPlan(planCode) {
  try {
    await apiRequest('/api/subscription/change-plan/', 'POST', { plan_code: planCode });
    showToast(`Switched to ${planCode.toUpperCase()} plan!`, 'success');
    await loadBillingView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== SETTINGS, CUSTOM FIELDS, STAGES & AUDIT ====================
async function loadSettingsView() {
  const root = document.getElementById('settingsDynamicRoot');
  root.className = 'space-y-6';
  try {
    const [settingsData, stagesData, cfData, auditData] = await Promise.all([
      apiRequest('/api/crm/settings/'),
      apiRequest('/api/crm/stages/'),
      apiRequest('/api/crm/custom-fields/'),
      isAdminOrOwner() ? apiRequest('/api/audit-logs/').catch(() => ({ results: [] })) : Promise.resolve({ results: [] }),
    ]);
    CRMState.crmSettings = settingsData;
    CRMState.stages = Array.isArray(stagesData) ? stagesData : (stagesData.results || []);
    CRMState.customFields = Array.isArray(cfData) ? cfData : (cfData.results || []);
    const logs = auditData.results || auditData || [];
    const admin = isAdminOrOwner();

    root.innerHTML = `
      <div>
        <h1 class="text-2xl font-extrabold text-slate-900">CRM Configuration, Schema &amp; Audit</h1>
        <p class="text-xs text-slate-500">Customize sales stages, dynamic custom fields, workspace defaults, and audit history.</p>
      </div>

      <!-- General CRM Settings -->
      <form onsubmit="handleSaveCrmSettings(event)" class="bg-white p-5 rounded-2xl border border-slate-200 space-y-4">
        <h3 class="text-sm font-bold text-slate-900">Workspace CRM Settings</h3>
        <div class="grid grid-cols-1 sm:grid-cols-4 gap-3 text-xs">
          <div><label class="block font-semibold text-slate-500 mb-1">Currency (ISO)</label><input id="setCurrency" value="${escapeHtml(settingsData.default_currency)}" ${!admin ? 'disabled' : ''} class="w-full px-3 py-2 border rounded-xl"></div>
          <div><label class="block font-semibold text-slate-500 mb-1">Fiscal Start Month</label><input type="number" min="1" max="12" id="setFiscalMonth" value="${settingsData.fiscal_year_start_month}" ${!admin ? 'disabled' : ''} class="w-full px-3 py-2 border rounded-xl"></div>
          <div><label class="block font-semibold text-slate-500 mb-1">Stale Deal Days</label><input type="number" min="1" id="setStaleDays" value="${settingsData.stale_deal_days}" ${!admin ? 'disabled' : ''} class="w-full px-3 py-2 border rounded-xl"></div>
          <div><label class="block font-semibold text-slate-500 mb-1">Default Lead Source</label><input id="setLeadSource" value="${escapeHtml(settingsData.default_lead_source)}" ${!admin ? 'disabled' : ''} class="w-full px-3 py-2 border rounded-xl"></div>
        </div>
        <div class="flex flex-wrap gap-6 text-xs text-slate-700">
          <label class="flex items-center space-x-2"><input type="checkbox" id="setDupEmail" ${settingsData.enable_duplicate_email_check ? 'checked' : ''} ${!admin ? 'disabled' : ''}><span>Prevent duplicate contact emails</span></label>
          <label class="flex items-center space-x-2"><input type="checkbox" id="setAutoComp" ${settingsData.auto_create_company_on_lead_convert ? 'checked' : ''} ${!admin ? 'disabled' : ''}><span>Auto-create company on lead convert</span></label>
        </div>
        ${admin ? '<button type="submit" class="px-4 py-2 bg-brand-600 text-white text-xs font-semibold rounded-xl hover:bg-brand-700">Save CRM Settings</button>' : ''}
      </form>

      <!-- Custom Fields Builder -->
      <div class="bg-white p-5 rounded-2xl border border-slate-200 space-y-4">
        <h3 class="text-sm font-bold text-slate-900">Custom Fields Builder</h3>
        ${admin ? `
          <form onsubmit="handleCreateCustomField(event)" class="grid grid-cols-1 sm:grid-cols-6 gap-2.5 text-xs items-end bg-slate-50 p-3.5 rounded-xl border border-slate-200">
            <div><label class="block font-semibold text-slate-500 mb-1">Entity</label><select id="cfEntityType" class="w-full px-2.5 py-2 border rounded-lg bg-white"><option value="contact">Contact</option><option value="company">Company</option><option value="lead">Lead</option><option value="deal">Deal</option></select></div>
            <div><label class="block font-semibold text-slate-500 mb-1">Label *</label><input id="cfLabel" required placeholder="e.g. Region" class="w-full px-2.5 py-2 border rounded-lg bg-white"></div>
            <div><label class="block font-semibold text-slate-500 mb-1">Type</label><select id="cfFieldType" onchange="document.getElementById('cfOptionsWrap').classList.toggle('hidden', this.value !== 'select')" class="w-full px-2.5 py-2 border rounded-lg bg-white"><option value="text">Text</option><option value="number">Number</option><option value="date">Date</option><option value="boolean">Boolean</option><option value="select">Select</option></select></div>
            <div id="cfOptionsWrap" class="hidden"><label class="block font-semibold text-slate-500 mb-1">Options (comma)</label><input id="cfOptionsInput" placeholder="NA,EMEA,APAC" class="w-full px-2.5 py-2 border rounded-lg bg-white"></div>
            <label class="flex items-center space-x-1.5 py-2"><input type="checkbox" id="cfIsRequired"><span>Required</span></label>
            <button type="submit" class="px-3 py-2 bg-brand-600 text-white font-semibold rounded-lg hover:bg-brand-700">+ Add Field</button>
          </form>` : ''}
        <div class="space-y-2">
          ${CRMState.customFields.length === 0 ? '<p class="text-xs text-slate-400">No custom fields defined yet.</p>' : CRMState.customFields.map((cf) => `
            <div class="flex items-center justify-between p-2.5 rounded-xl border border-slate-200 text-xs">
              <div><span class="font-bold uppercase px-2 py-0.5 rounded bg-indigo-50 text-brand-700 mr-2">${escapeHtml(cf.entity_type)}</span><strong>${escapeHtml(cf.label)}</strong> <code class="text-slate-400">(${escapeHtml(cf.key)} · ${escapeHtml(cf.field_type)})</code> ${cf.is_required ? '<span class="text-rose-600 font-semibold">*Required</span>' : ''}</div>
              ${admin ? `<button onclick="deleteCustomField(${cf.id})" class="text-rose-600 hover:underline">Delete</button>` : ''}
            </div>`).join('')}
        </div>
      </div>

      <!-- Pipeline Stages Config -->
      <div class="bg-white p-5 rounded-2xl border border-slate-200 space-y-4">
        <h3 class="text-sm font-bold text-slate-900">Sales Pipeline Stages</h3>
        ${admin ? `
          <form onsubmit="handleCreatePipelineStage(event)" class="grid grid-cols-1 sm:grid-cols-5 gap-2.5 text-xs items-end bg-slate-50 p-3.5 rounded-xl border border-slate-200">
            <div><label class="block font-semibold text-slate-500 mb-1">Stage Name *</label><input id="stageNameInput" required placeholder="Legal Review" class="w-full px-2.5 py-2 border rounded-lg bg-white"></div>
            <div><label class="block font-semibold text-slate-500 mb-1">Probability %</label><input type="number" min="0" max="100" id="stageProbInput" value="60" class="w-full px-2.5 py-2 border rounded-lg bg-white"></div>
            <div><label class="block font-semibold text-slate-500 mb-1">Type</label><select id="stageTypeInput" class="w-full px-2.5 py-2 border rounded-lg bg-white"><option value="open">Open</option><option value="won">Won</option><option value="lost">Lost</option></select></div>
            <div><label class="block font-semibold text-slate-500 mb-1">Order</label><input type="number" min="0" id="stageOrderInput" value="${CRMState.stages.length + 1}" class="w-full px-2.5 py-2 border rounded-lg bg-white"></div>
            <button type="submit" class="px-3 py-2 bg-brand-600 text-white font-semibold rounded-lg hover:bg-brand-700">+ Add Stage</button>
          </form>` : ''}
        <div class="space-y-2">
          ${CRMState.stages.map((s) => `
            <div class="flex items-center justify-between p-2.5 rounded-xl border border-slate-200 text-xs">
              <div class="flex items-center space-x-2">
                <span class="w-3 h-3 rounded-full" style="background:${escapeHtml(s.color)}"></span>
                <strong>${escapeHtml(s.name)}</strong>
                <span class="text-slate-400">(${s.probability}% · ${escapeHtml(s.stage_type)} · order ${s.order})</span>
              </div>
              ${admin ? `<button onclick="deletePipelineStage(${s.id})" class="text-rose-600 hover:underline">Delete</button>` : ''}
            </div>`).join('')}
        </div>
      </div>

      <!-- Audit Trail -->
      <div class="bg-white p-5 rounded-2xl border border-slate-200 space-y-3">
        <h3 class="text-sm font-bold text-slate-900">Organization Audit Trail</h3>
        ${!admin ? '<p class="text-xs text-slate-400">Admin or Owner privileges required to view full audit logs.</p>' : `
          <div class="overflow-x-auto">
            <table class="w-full text-left text-xs">
              <thead class="bg-slate-50 text-slate-500 uppercase font-bold"><tr><th class="px-3 py-2">Time</th><th class="px-3 py-2">Action</th><th class="px-3 py-2">Actor</th><th class="px-3 py-2">Resource</th></tr></thead>
              <tbody class="divide-y divide-slate-100">
                ${logs.length === 0 ? '<tr><td colspan="4" class="px-3 py-4 text-center text-slate-400">No audit entries.</td></tr>' : logs.map((l) => `
                  <tr><td class="px-3 py-2 text-slate-400">${formatDateTime(l.created_at)}</td><td class="px-3 py-2 font-mono font-semibold">${escapeHtml(l.action)}</td><td class="px-3 py-2">${escapeHtml(l.actor_username || 'System')}</td><td class="px-3 py-2">${escapeHtml(l.resource_type)} #${escapeHtml(l.resource_id || '—')}</td></tr>`).join('')}
              </tbody>
            </table>
          </div>`}
      </div>`;
  } catch (err) {
    root.innerHTML = `<div class="bg-white p-6 rounded-2xl border text-xs text-rose-600">${escapeHtml(err.message)}</div>`;
  }
}

async function handleSaveCrmSettings(e) {
  e.preventDefault();
  try {
    const res = await apiRequest('/api/crm/settings/', 'PATCH', {
      default_currency: document.getElementById('setCurrency').value.trim(),
      fiscal_year_start_month: Number(document.getElementById('setFiscalMonth').value),
      stale_deal_days: Number(document.getElementById('setStaleDays').value),
      default_lead_source: document.getElementById('setLeadSource').value.trim(),
      enable_duplicate_email_check: document.getElementById('setDupEmail').checked,
      auto_create_company_on_lead_convert: document.getElementById('setAutoComp').checked,
    });
    CRMState.crmSettings = res;
    showToast('CRM settings saved.', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function handleCreateCustomField(e) {
  e.preventDefault();
  const ftype = document.getElementById('cfFieldType').value;
  const rawOpts = (document.getElementById('cfOptionsInput')?.value || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  try {
    await apiRequest('/api/crm/custom-fields/', 'POST', {
      entity_type: document.getElementById('cfEntityType').value,
      label: document.getElementById('cfLabel').value.trim(),
      field_type: ftype,
      options: ftype === 'select' ? rawOpts : [],
      is_required: document.getElementById('cfIsRequired').checked,
    });
    showToast('Custom field added!', 'success');
    await loadSettingsView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function deleteCustomField(id) {
  try {
    await apiRequest(`/api/crm/custom-fields/${id}/`, 'DELETE');
    showToast('Custom field deleted.', 'info');
    await loadSettingsView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function handleCreatePipelineStage(e) {
  e.preventDefault();
  try {
    await apiRequest('/api/crm/stages/', 'POST', {
      name: document.getElementById('stageNameInput').value.trim(),
      probability: Number(document.getElementById('stageProbInput').value || 0),
      stage_type: document.getElementById('stageTypeInput').value,
      order: Number(document.getElementById('stageOrderInput').value || 0),
    });
    showToast('Pipeline stage added!', 'success');
    await loadSettingsView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function deletePipelineStage(id) {
  try {
    await apiRequest(`/api/crm/stages/${id}/`, 'DELETE');
    showToast('Stage removed.', 'info');
    await loadSettingsView();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

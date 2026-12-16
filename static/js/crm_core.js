/* SaaSForge CRM — Core Views: Dashboard, Contacts, Companies, Leads, Deals Kanban, Activities & Tasks, Detail Drawer */

async function initCrmApp() {
  renderAuthVisibility();
  if (!CRMState.authToken) return;
  try {
    await loadOrganizations();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function bootstrapOrgContext() {
  if (!CRMState.orgSlug) return;
  try {
    const [settingsRes, stagesRes, cfRes, membersRes] = await Promise.all([
      apiRequest('/api/crm/settings/').catch(() => null),
      apiRequest('/api/crm/stages/').catch(() => []),
      apiRequest('/api/crm/custom-fields/?is_active=true').catch(() => []),
      apiRequest('/api/members/').catch(() => []),
    ]);
    CRMState.crmSettings = settingsRes;
    CRMState.stages = Array.isArray(stagesRes) ? stagesRes : (stagesRes.results || []);
    CRMState.customFields = Array.isArray(cfRes) ? cfRes : (cfRes.results || []);
    CRMState.members = Array.isArray(membersRes) ? membersRes : (membersRes.results || []);
    populateAssigneeSelects();
    populateCompanyDropdowns();
    if (typeof loadCrmChatHistory === 'function') loadCrmChatHistory();
    await switchSection(CRMState.activeSection || 'dashboard');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

function populateAssigneeSelects() {
  const optionsHtml = '<option value="">Unassigned</option>' + CRMState.members.map((m) => {
    const u = m.user || {};
    const label = `${u.first_name || ''} ${u.last_name || ''}`.trim() || u.username || `User #${u.id}`;
    return `<option value="${u.id}">${escapeHtml(label)} (${escapeHtml(m.role)})</option>`;
  }).join('');

  ['leadAssignedTo', 'dealAssignedTo', 'actAssignedTo', 'taskAssignedTo', 'reportOwnerFilter'].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    if (id === 'reportOwnerFilter') {
      el.innerHTML = '<option value="">All Owners</option>' + CRMState.members.map((m) => {
        const u = m.user || {};
        return `<option value="${u.id}">${escapeHtml(u.username || `User #${u.id}`)}</option>`;
      }).join('');
    } else {
      el.innerHTML = optionsHtml;
    }
  });
}

async function populateCompanyDropdowns() {
  try {
    const data = await apiRequest('/api/crm/companies/?is_archived=false');
    CRMState.companies = data.results || data || [];
    const html = '<option value="">None / Independent</option>' +
      CRMState.companies.map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join('');
    ['contactCompanySelect', 'dealCompanySelect', 'convertExistingCompany'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.innerHTML = html;
    });
  } catch (_) {
    // non-fatal
  }
}

async function populateContactsAndStagesForForms() {
  const stageSel = document.getElementById('dealStageSelect');
  const convStageSel = document.getElementById('convertDealStage');
  const activeStages = CRMState.stages.filter((s) => s.is_active);
  const stageHtml = activeStages.map((s) => `<option value="${s.id}">${escapeHtml(s.name)} (${s.probability}%)</option>`).join('');
  if (stageSel) stageSel.innerHTML = stageHtml;
  if (convStageSel) convStageSel.innerHTML = stageHtml;

  try {
    const cdata = await apiRequest('/api/crm/contacts/?is_archived=false');
    const clist = cdata.results || cdata || [];
    const cHtml = '<option value="">None</option>' +
      clist.map((c) => `<option value="${c.id}">${escapeHtml(c.full_name || c.email || `Contact #${c.id}`)}</option>`).join('');
    ['dealContactSelect', 'actContactSelect', 'taskContactSelect'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.innerHTML = cHtml;
    });
  } catch (_) {}
}

function renderCustomFieldInputs(entityType, containerId, existingValues = {}) {
  const container = document.getElementById(containerId);
  if (!container) return;
  const defs = CRMState.customFields.filter((f) => f.entity_type === entityType && f.is_active);
  if (defs.length === 0) {
    container.innerHTML = '';
    container.classList.add('hidden');
    return;
  }
  container.classList.remove('hidden');
  container.innerHTML = `
    <div class="pt-3 border-t border-slate-100">
      <p class="text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-2">Custom Fields</p>
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
        ${defs.map((def) => {
          const val = existingValues && existingValues[def.key] !== undefined ? existingValues[def.key] : '';
          const reqAttr = def.is_required ? 'required' : '';
          const reqMark = def.is_required ? '<span class="text-rose-500">*</span>' : '';
          const dataAttr = `data-cf-key="${escapeHtml(def.key)}" data-cf-type="${escapeHtml(def.field_type)}"`;
          if (def.field_type === 'select') {
            const opts = (def.options || []).map((o) =>
              `<option value="${escapeHtml(o)}" ${val === o ? 'selected' : ''}>${escapeHtml(o)}</option>`
            ).join('');
            return `<div>
              <label class="block text-xs font-semibold text-slate-600 mb-1">${escapeHtml(def.label)} ${reqMark}</label>
              <select ${dataAttr} ${reqAttr} class="cf-input w-full px-3 py-2 border border-slate-300 rounded-lg text-sm">
                <option value="">Select...</option>${opts}
              </select></div>`;
          }
          if (def.field_type === 'boolean') {
            return `<div class="flex items-center space-x-2 pt-5">
              <input type="checkbox" ${dataAttr} ${val === true ? 'checked' : ''} class="cf-input h-4 w-4 text-brand-600 rounded border-slate-300">
              <label class="text-xs font-semibold text-slate-700">${escapeHtml(def.label)}</label>
            </div>`;
          }
          const inputType = def.field_type === 'number' ? 'number' : (def.field_type === 'date' ? 'date' : 'text');
          const stepAttr = def.field_type === 'number' ? 'step="any"' : '';
          return `<div>
            <label class="block text-xs font-semibold text-slate-600 mb-1">${escapeHtml(def.label)} ${reqMark}</label>
            <input type="${inputType}" ${stepAttr} ${dataAttr} ${reqAttr} value="${escapeHtml(val)}" class="cf-input w-full px-3 py-2 border border-slate-300 rounded-lg text-sm">
          </div>`;
        }).join('')}
      </div>
    </div>`;
}

function collectCustomFieldValues(containerId) {
  const container = document.getElementById(containerId);
  if (!container) return {};
  const payload = {};
  container.querySelectorAll('.cf-input').forEach((el) => {
    const key = el.getAttribute('data-cf-key');
    const ftype = el.getAttribute('data-cf-type');
    if (ftype === 'boolean') {
      payload[key] = el.checked;
    } else if (ftype === 'number') {
      if (el.value !== '') payload[key] = Number(el.value);
    } else if (el.value !== '') {
      payload[key] = el.value;
    }
  });
  return payload;
}

async function switchSection(section) {
  CRMState.activeSection = section;
  const sections = [
    'dashboard', 'contacts', 'companies', 'leads', 'deals', 'activities',
    'reports', 'team', 'billing', 'settings',
    'ai-dashboard', 'ai-agent', 'ai-meetings', 'ai-workflows',
  ];
  sections.forEach((s) => {
    const panel = document.getElementById(`sec-${s}`);
    const navBtn = document.getElementById(`nav-${s}`);
    if (panel) panel.classList.toggle('hidden', s !== section);
    if (navBtn) {
      navBtn.className = s === section
        ? 'w-full flex items-center space-x-3 px-3 py-2.5 rounded-xl text-sm font-semibold bg-brand-50 text-brand-700 border border-indigo-100'
        : 'w-full flex items-center space-x-3 px-3 py-2.5 rounded-xl text-sm font-medium text-slate-600 hover:bg-slate-100 hover:text-slate-900 transition';
    }
  });
  toggleMobileSidebar(false);
  updateRbacUi();

  if (section === 'dashboard') await loadCrmDashboard();
  else if (section === 'contacts') await loadContacts();
  else if (section === 'companies') await loadCompanies();
  else if (section === 'leads') await loadLeads();
  else if (section === 'deals') await loadDeals();
  else if (section === 'activities') await loadActivitiesAndTasks();
  else if (section === 'reports' && typeof loadReportsView === 'function') await loadReportsView();
  else if (section === 'team' && typeof loadTeamView === 'function') await loadTeamView();
  else if (section === 'billing' && typeof loadBillingView === 'function') await loadBillingView();
  else if (section === 'settings' && typeof loadSettingsView === 'function') await loadSettingsView();
  else if (section.startsWith('ai-') && typeof loadAiSection === 'function') await loadAiSection(section);
}

// ==================== DASHBOARD ====================
async function loadCrmDashboard() {
  try {
    const data = await apiRequest('/api/crm/dashboard/');
    const cur = (data.revenue && data.revenue.currency) || 'USD';
    document.getElementById('dashContactsCount').innerText = data.counts.contacts;
    document.getElementById('dashCompaniesCount').innerText = data.counts.companies;
    document.getElementById('dashLeadsCount').innerText = data.counts.leads;
    document.getElementById('dashOpenDealsCount').innerText = data.counts.open_deals;
    document.getElementById('dashWonRevenue').innerText = formatMoney(data.revenue.won_revenue, cur);
    document.getElementById('dashPipelineValue').innerText = formatMoney(data.revenue.open_pipeline_value, cur);
    document.getElementById('dashWeightedForecast').innerText = formatMoney(data.revenue.weighted_forecast, cur);
    document.getElementById('dashLeadConvRate').innerText = `${data.conversion.lead_conversion_rate}%`;
    document.getElementById('dashWinRate').innerText = `${data.conversion.deal_win_rate}%`;

    // Pipeline stage visual bars
    const stages = data.pipeline_stages || [];
    const maxVal = Math.max(1, ...stages.map((s) => Number(s.total_value || 0)));
    const pipeEl = document.getElementById('dashPipelineChart');
    if (stages.length === 0) {
      pipeEl.innerHTML = '<p class="text-xs text-slate-400">No pipeline stages configured yet.</p>';
    } else {
      pipeEl.innerHTML = stages.map((s) => {
        const pct = Math.max(4, Math.round((Number(s.total_value || 0) / maxVal) * 100));
        return `
          <div class="space-y-1">
            <div class="flex justify-between text-xs">
              <span class="font-semibold text-slate-700">${escapeHtml(s.name)} <span class="text-slate-400 font-normal">(${s.count} deals)</span></span>
              <span class="font-bold text-slate-900">${formatMoney(s.total_value, cur)}</span>
            </div>
            <div class="w-full bg-slate-100 rounded-full h-2.5 overflow-hidden">
              <div class="h-2.5 rounded-full transition-all duration-500" style="width:${Number(s.total_value) > 0 ? pct : 0}%; background-color:${escapeHtml(s.color || '#6366f1')}"></div>
            </div>
          </div>`;
      }).join('');
    }

    // Upcoming tasks & activities
    const upEl = document.getElementById('dashUpcomingList');
    const items = [
      ...(data.upcoming_tasks || []).map((t) => ({ kind: 'task', title: t.title, sub: `Due ${formatDateTime(t.due_at)} · ${t.priority}`, id: t.id })),
      ...(data.upcoming_activities || []).map((a) => ({ kind: 'activity', title: a.subject, sub: `${a.activity_type} · ${formatDateTime(a.scheduled_at)}`, id: a.id })),
    ].slice(0, 7);
    if (items.length === 0) {
      upEl.innerHTML = '<p class="text-xs text-slate-400 py-4 text-center">No upcoming tasks or scheduled activities.</p>';
    } else {
      upEl.innerHTML = items.map((it) => `
        <div onclick="switchSection('activities')" class="flex items-center justify-between p-2.5 rounded-lg border border-slate-100 hover:bg-slate-50 cursor-pointer">
          <div class="min-w-0">
            <p class="text-xs font-semibold text-slate-800 truncate">${escapeHtml(it.title)}</p>
            <p class="text-[11px] text-slate-400">${escapeHtml(it.sub)}</p>
          </div>
          <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-indigo-50 text-brand-700 shrink-0">${it.kind}</span>
        </div>`).join('');
    }

    // Recent updates
    const recEl = document.getElementById('dashRecentUpdates');
    const logs = data.recent_updates || [];
    if (logs.length === 0) {
      recEl.innerHTML = '<p class="text-xs text-slate-400 py-4 text-center">No recent organization activity yet.</p>';
    } else {
      recEl.innerHTML = logs.map((log) => `
        <div class="flex items-start space-x-2.5 text-xs py-2 border-b border-slate-100 last:border-0">
          <span class="w-2 h-2 rounded-full bg-brand-500 mt-1.5 shrink-0"></span>
          <div class="min-w-0 flex-1">
            <p class="text-slate-800"><span class="font-semibold">${escapeHtml(log.actor)}</span> · <span class="font-mono text-[11px] text-brand-700">${escapeHtml(log.action)}</span></p>
            <p class="text-[11px] text-slate-400">${escapeHtml(log.resource_type)} #${escapeHtml(log.resource_id || '—')} · ${formatDateTime(log.created_at)}</p>
          </div>
        </div>`).join('');
    }
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== CONTACTS ====================
async function loadContacts(page = CRMState.contactsPage) {
  CRMState.contactsPage = page;
  const search = (document.getElementById('contactsSearchInput')?.value || '').trim();
  const stage = document.getElementById('contactsStageFilter')?.value || '';
  const tbody = document.getElementById('contactsTableBody');
  tbody.innerHTML = '<tr><td colspan="6" class="px-5 py-6 text-center text-xs text-slate-400">Loading contacts...</td></tr>';

  try {
    let url = `/api/crm/contacts/?page=${page}&is_archived=false`;
    if (search) url += `&search=${encodeURIComponent(search)}`;
    if (stage) url += `&lifecycle_stage=${encodeURIComponent(stage)}`;
    const data = await apiRequest(url);
    const rows = data.results || data || [];
    CRMState.contacts = rows;

    if (rows.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" class="px-5 py-10 text-center">
        <p class="text-sm font-semibold text-slate-600">No contacts found</p>
        <p class="text-xs text-slate-400 mt-1">Create a contact or import a CSV to start managing relationships.</p>
      </td></tr>`;
    } else {
      tbody.innerHTML = rows.map((c) => `
        <tr class="hover:bg-slate-50 cursor-pointer transition" onclick="openEntityDrawer('contact', ${c.id})">
          <td class="px-5 py-3.5">
            <div class="font-semibold text-slate-900 text-sm">${escapeHtml(c.full_name || `${c.first_name} ${c.last_name}`.trim())}</div>
            <div class="text-xs text-slate-400">${escapeHtml(c.job_title || '—')}</div>
          </td>
          <td class="px-5 py-3.5 text-xs text-slate-600">${escapeHtml(c.email || '—')}</td>
          <td class="px-5 py-3.5 text-xs text-slate-700 font-medium">${escapeHtml((c.company_profile_detail && c.company_profile_detail.name) || c.company || '—')}</td>
          <td class="px-5 py-3.5"><span class="text-[11px] font-bold uppercase px-2 py-0.5 rounded-full bg-indigo-50 text-brand-700">${escapeHtml(c.lifecycle_stage)}</span></td>
          <td class="px-5 py-3.5 text-xs text-slate-500">${escapeHtml(c.phone || '—')}</td>
          <td class="px-5 py-3.5 text-right space-x-2" onclick="event.stopPropagation()">
            ${!isViewer() ? `
              <button onclick="openContactModal(${c.id})" title="Edit" class="text-slate-400 hover:text-brand-600"><i class="fa-solid fa-pen"></i></button>
              <button onclick="deleteCrmEntity('contacts', ${c.id}, loadContacts)" title="Delete" class="text-slate-400 hover:text-rose-600"><i class="fa-solid fa-trash"></i></button>
            ` : ''}
          </td>
        </tr>`).join('');
    }
    renderPaginationControls('contactsPagination', data, loadContacts);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="px-5 py-6 text-center text-xs text-rose-500">${escapeHtml(err.message)}</td></tr>`;
  }
}

function openContactModal(contactId = null) {
  populateCompanyDropdowns();
  const form = document.getElementById('contactForm');
  form.reset();
  document.getElementById('contactEditId').value = contactId || '';
  document.getElementById('contactModalTitle').innerText = contactId ? 'Edit Contact' : 'New Contact';

  let customVals = {};
  if (contactId) {
    const c = CRMState.contacts.find((x) => x.id === contactId);
    if (c) {
      document.getElementById('contactFirstName').value = c.first_name || '';
      document.getElementById('contactLastName').value = c.last_name || '';
      document.getElementById('contactEmail').value = c.email || '';
      document.getElementById('contactPhone').value = c.phone || '';
      document.getElementById('contactJobTitle').value = c.job_title || '';
      document.getElementById('contactCompanySelect').value = c.company_profile || '';
      document.getElementById('contactLifecycle').value = c.lifecycle_stage || 'lead';
      document.getElementById('contactLeadSource').value = c.lead_source || '';
      customVals = c.custom_fields || {};
    }
  }
  renderCustomFieldInputs('contact', 'contactCustomFieldsContainer', customVals);
  openModal('contactModal');
}

async function handleSaveContact(e) {
  e.preventDefault();
  const id = document.getElementById('contactEditId').value;
  const companyProfileId = document.getElementById('contactCompanySelect').value;
  const payload = {
    first_name: document.getElementById('contactFirstName').value.trim(),
    last_name: document.getElementById('contactLastName').value.trim(),
    email: document.getElementById('contactEmail').value.trim(),
    phone: document.getElementById('contactPhone').value.trim(),
    job_title: document.getElementById('contactJobTitle').value.trim(),
    company_profile: companyProfileId ? Number(companyProfileId) : null,
    lifecycle_stage: document.getElementById('contactLifecycle').value,
    lead_source: document.getElementById('contactLeadSource').value.trim(),
    custom_fields: collectCustomFieldValues('contactCustomFieldsContainer'),
  };
  try {
    if (id) {
      await apiRequest(`/api/crm/contacts/${id}/`, 'PATCH', payload);
      showToast('Contact updated.', 'success');
    } else {
      await apiRequest('/api/crm/contacts/', 'POST', payload);
      showToast('Contact created.', 'success');
    }
    closeModal('contactModal');
    await loadContacts();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== COMPANIES ====================
async function loadCompanies(page = CRMState.companiesPage) {
  CRMState.companiesPage = page;
  const search = (document.getElementById('companiesSearchInput')?.value || '').trim();
  const size = document.getElementById('companiesSizeFilter')?.value || '';
  const tbody = document.getElementById('companiesTableBody');
  tbody.innerHTML = '<tr><td colspan="6" class="px-5 py-6 text-center text-xs text-slate-400">Loading companies...</td></tr>';

  try {
    let url = `/api/crm/companies/?page=${page}&is_archived=false`;
    if (search) url += `&search=${encodeURIComponent(search)}`;
    if (size) url += `&company_size=${encodeURIComponent(size)}`;
    const data = await apiRequest(url);
    const rows = data.results || data || [];
    CRMState.companies = rows;

    if (rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="px-5 py-10 text-center text-xs text-slate-400">No companies found. Create your first account profile.</td></tr>';
    } else {
      tbody.innerHTML = rows.map((c) => `
        <tr class="hover:bg-slate-50 cursor-pointer transition" onclick="openEntityDrawer('company', ${c.id})">
          <td class="px-5 py-3.5">
            <div class="font-semibold text-slate-900 text-sm">${escapeHtml(c.name)}</div>
            <div class="text-xs text-slate-400">${escapeHtml(c.domain || '—')}</div>
          </td>
          <td class="px-5 py-3.5 text-xs text-slate-600">${escapeHtml(c.industry || '—')}</td>
          <td class="px-5 py-3.5 text-xs text-slate-600">${escapeHtml(c.company_size || '—')}</td>
          <td class="px-5 py-3.5 text-xs font-semibold text-slate-700">${c.annual_revenue ? formatMoney(c.annual_revenue) : '—'}</td>
          <td class="px-5 py-3.5"><span class="text-xs font-semibold px-2 py-0.5 rounded-full bg-slate-100 text-slate-700">${c.contacts_count || 0}</span></td>
          <td class="px-5 py-3.5 text-right space-x-2" onclick="event.stopPropagation()">
            ${!isViewer() ? `
              <button onclick="openCompanyModal(${c.id})" class="text-slate-400 hover:text-brand-600"><i class="fa-solid fa-pen"></i></button>
              <button onclick="deleteCrmEntity('companies', ${c.id}, loadCompanies)" class="text-slate-400 hover:text-rose-600"><i class="fa-solid fa-trash"></i></button>
            ` : ''}
          </td>
        </tr>`).join('');
    }
    renderPaginationControls('companiesPagination', data, loadCompanies);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="px-5 py-6 text-center text-xs text-rose-500">${escapeHtml(err.message)}</td></tr>`;
  }
}

function openCompanyModal(companyId = null) {
  document.getElementById('companyForm').reset();
  document.getElementById('companyEditId').value = companyId || '';
  document.getElementById('companyModalTitle').innerText = companyId ? 'Edit Company' : 'New Company';
  let customVals = {};
  if (companyId) {
    const c = CRMState.companies.find((x) => x.id === companyId);
    if (c) {
      document.getElementById('companyName').value = c.name || '';
      document.getElementById('companyDomain').value = c.domain || '';
      document.getElementById('companyIndustry').value = c.industry || '';
      document.getElementById('companySize').value = c.company_size || '';
      document.getElementById('companyRevenue').value = c.annual_revenue || '';
      document.getElementById('companyPhone').value = c.phone || '';
      document.getElementById('companyCity').value = c.city || '';
      document.getElementById('companyCountry').value = c.country || '';
      customVals = c.custom_fields || {};
    }
  }
  renderCustomFieldInputs('company', 'companyCustomFieldsContainer', customVals);
  openModal('companyModal');
}

async function handleSaveCompany(e) {
  e.preventDefault();
  const id = document.getElementById('companyEditId').value;
  const rev = document.getElementById('companyRevenue').value;
  const payload = {
    name: document.getElementById('companyName').value.trim(),
    domain: document.getElementById('companyDomain').value.trim(),
    industry: document.getElementById('companyIndustry').value.trim(),
    company_size: document.getElementById('companySize').value,
    annual_revenue: rev ? Number(rev) : null,
    phone: document.getElementById('companyPhone').value.trim(),
    city: document.getElementById('companyCity').value.trim(),
    country: document.getElementById('companyCountry').value.trim(),
    custom_fields: collectCustomFieldValues('companyCustomFieldsContainer'),
  };
  try {
    if (id) {
      await apiRequest(`/api/crm/companies/${id}/`, 'PATCH', payload);
      showToast('Company updated.', 'success');
    } else {
      await apiRequest('/api/crm/companies/', 'POST', payload);
      showToast('Company created.', 'success');
    }
    closeModal('companyModal');
    await Promise.all([loadCompanies(), populateCompanyDropdowns()]);
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== LEADS ====================
async function loadLeads(page = CRMState.leadsPage) {
  CRMState.leadsPage = page;
  const search = (document.getElementById('leadsSearchInput')?.value || '').trim();
  const statusVal = document.getElementById('leadsStatusFilter')?.value || '';
  const sourceVal = document.getElementById('leadsSourceFilter')?.value || '';
  const tbody = document.getElementById('leadsTableBody');
  tbody.innerHTML = '<tr><td colspan="6" class="px-5 py-6 text-center text-xs text-slate-400">Loading leads...</td></tr>';

  try {
    let url = `/api/crm/leads/?page=${page}`;
    if (search) url += `&search=${encodeURIComponent(search)}`;
    if (statusVal) url += `&status=${encodeURIComponent(statusVal)}`;
    if (sourceVal) url += `&source=${encodeURIComponent(sourceVal)}`;
    const data = await apiRequest(url);
    const rows = data.results || data || [];
    CRMState.leads = rows;

    if (rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="px-5 py-10 text-center text-xs text-slate-400">No leads match your filters.</td></tr>';
    } else {
      const badgeMap = {
        new: 'bg-sky-50 text-sky-700',
        contacted: 'bg-indigo-50 text-brand-700',
        qualified: 'bg-emerald-50 text-emerald-700',
        unqualified: 'bg-slate-100 text-slate-600',
        converted: 'bg-purple-50 text-purple-700',
        lost: 'bg-rose-50 text-rose-700',
      };
      tbody.innerHTML = rows.map((l) => `
        <tr class="hover:bg-slate-50 cursor-pointer transition" onclick="openEntityDrawer('lead', ${l.id})">
          <td class="px-5 py-3.5">
            <div class="font-semibold text-slate-900 text-sm">${escapeHtml(l.full_name || l.first_name)}</div>
            <div class="text-xs text-slate-400">${escapeHtml(l.company_name || l.email || '—')}</div>
          </td>
          <td class="px-5 py-3.5"><span class="text-[11px] font-bold uppercase px-2 py-0.5 rounded-full ${badgeMap[l.status] || 'bg-slate-100'}">${escapeHtml(l.status)}</span></td>
          <td class="px-5 py-3.5 text-xs text-slate-600 capitalize">${escapeHtml(l.source)}</td>
          <td class="px-5 py-3.5">
            <div class="flex items-center space-x-2">
              <div class="w-14 bg-slate-200 h-1.5 rounded-full overflow-hidden"><div class="bg-brand-600 h-1.5" style="width:${l.score}%"></div></div>
              <span class="text-xs font-bold text-slate-700">${l.score}</span>
            </div>
          </td>
          <td class="px-5 py-3.5 text-xs font-semibold text-slate-700">${l.estimated_value ? formatMoney(l.estimated_value) : '—'}</td>
          <td class="px-5 py-3.5 text-right space-x-2" onclick="event.stopPropagation()">
            ${!isViewer() && l.status !== 'converted' ? `<button onclick="openConvertLeadModal(${l.id})" class="text-[11px] font-bold px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 hover:bg-emerald-100 border border-emerald-200">Convert</button>` : ''}
            ${!isViewer() ? `
              <button onclick="openLeadModal(${l.id})" class="text-slate-400 hover:text-brand-600"><i class="fa-solid fa-pen"></i></button>
              <button onclick="deleteCrmEntity('leads', ${l.id}, loadLeads)" class="text-slate-400 hover:text-rose-600"><i class="fa-solid fa-trash"></i></button>
            ` : ''}
          </td>
        </tr>`).join('');
    }
    renderPaginationControls('leadsPagination', data, loadLeads);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="px-5 py-6 text-center text-xs text-rose-500">${escapeHtml(err.message)}</td></tr>`;
  }
}

function openLeadModal(leadId = null) {
  document.getElementById('leadForm').reset();
  document.getElementById('leadEditId').value = leadId || '';
  document.getElementById('leadModalTitle').innerText = leadId ? 'Edit Lead' : 'New Lead';
  let customVals = {};
  if (leadId) {
    const l = CRMState.leads.find((x) => x.id === leadId);
    if (l) {
      document.getElementById('leadFirstName').value = l.first_name || '';
      document.getElementById('leadLastName').value = l.last_name || '';
      document.getElementById('leadEmail').value = l.email || '';
      document.getElementById('leadPhone').value = l.phone || '';
      document.getElementById('leadCompanyName').value = l.company_name || '';
      document.getElementById('leadStatus').value = l.status || 'new';
      document.getElementById('leadSource').value = l.source || 'website';
      document.getElementById('leadScore').value = l.score ?? 50;
      document.getElementById('leadEstValue').value = l.estimated_value || '';
      document.getElementById('leadAssignedTo').value = l.assigned_to_id || '';
      customVals = l.custom_fields || {};
    }
  }
  renderCustomFieldInputs('lead', 'leadCustomFieldsContainer', customVals);
  openModal('leadModal');
}

async function handleSaveLead(e) {
  e.preventDefault();
  const id = document.getElementById('leadEditId').value;
  const est = document.getElementById('leadEstValue').value;
  const assigned = document.getElementById('leadAssignedTo').value;
  const payload = {
    first_name: document.getElementById('leadFirstName').value.trim(),
    last_name: document.getElementById('leadLastName').value.trim(),
    email: document.getElementById('leadEmail').value.trim(),
    phone: document.getElementById('leadPhone').value.trim(),
    company_name: document.getElementById('leadCompanyName').value.trim(),
    status: document.getElementById('leadStatus').value,
    source: document.getElementById('leadSource').value,
    score: Number(document.getElementById('leadScore').value || 0),
    estimated_value: est ? Number(est) : null,
    assigned_to_id: assigned ? Number(assigned) : null,
    custom_fields: collectCustomFieldValues('leadCustomFieldsContainer'),
  };
  try {
    if (id) {
      await apiRequest(`/api/crm/leads/${id}/`, 'PATCH', payload);
      showToast('Lead updated.', 'success');
    } else {
      await apiRequest('/api/crm/leads/', 'POST', payload);
      showToast('Lead created.', 'success');
    }
    closeModal('leadModal');
    await loadLeads();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function openConvertLeadModal(leadId) {
  await populateContactsAndStagesForForms();
  await populateCompanyDropdowns();
  const lead = CRMState.leads.find((x) => x.id === leadId);
  document.getElementById('convertLeadId').value = leadId;
  document.getElementById('convertLeadSubtitle').innerText = lead
    ? `Converting ${lead.full_name || lead.first_name}${lead.company_name ? ' (' + lead.company_name + ')' : ''}`
    : '';
  document.getElementById('convertDealTitle').value = lead
    ? `${lead.company_name || lead.first_name} Deal`
    : '';
  document.getElementById('convertDealAmount').value = lead && lead.estimated_value ? lead.estimated_value : '5000';
  openModal('convertLeadModal');
}

async function handleConvertLead(e) {
  e.preventDefault();
  const leadId = document.getElementById('convertLeadId').value;
  const existingComp = document.getElementById('convertExistingCompany').value;
  const createDeal = document.getElementById('convertCreateDeal').checked;
  const payload = {
    create_company: document.getElementById('convertCreateCompany').checked,
    existing_company_id: existingComp ? Number(existingComp) : null,
    create_deal: createDeal,
    deal_title: document.getElementById('convertDealTitle').value.trim(),
    deal_amount: document.getElementById('convertDealAmount').value ? Number(document.getElementById('convertDealAmount').value) : null,
    stage_id: document.getElementById('convertDealStage').value ? Number(document.getElementById('convertDealStage').value) : null,
  };
  try {
    await apiRequest(`/api/crm/leads/${leadId}/convert/`, 'POST', payload);
    closeModal('convertLeadModal');
    showToast('Lead converted into Contact, Company & Deal!', 'success');
    await Promise.all([loadLeads(), populateCompanyDropdowns()]);
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== DEALS & KANBAN ====================
function toggleDealsViewMode(mode) {
  CRMState.dealsViewMode = mode;
  document.getElementById('dealsKanbanContainer').classList.toggle('hidden', mode !== 'kanban');
  document.getElementById('dealsTableContainer').classList.toggle('hidden', mode !== 'table');
  document.getElementById('btnDealsKanban').className = mode === 'kanban'
    ? 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-brand-600 text-white'
    : 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-slate-100 text-slate-700';
  document.getElementById('btnDealsTable').className = mode === 'table'
    ? 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-brand-600 text-white'
    : 'px-3 py-1.5 text-xs font-semibold rounded-lg bg-slate-100 text-slate-700';
}

async function loadDeals() {
  const board = document.getElementById('dealsKanbanContainer');
  board.innerHTML = '<div class="text-xs text-slate-400 p-6">Loading sales pipeline...</div>';
  try {
    const search = (document.getElementById('dealsSearchInput')?.value || '').trim();
    const kanban = await apiRequest('/api/crm/deals/kanban/');
    const cur = (CRMState.crmSettings && CRMState.crmSettings.default_currency) || 'USD';
    document.getElementById('kanbanOpenTotal').innerText = formatMoney(kanban.totals.open_pipeline_value, cur);
    document.getElementById('kanbanWeightedTotal').innerText = formatMoney(kanban.totals.weighted_pipeline_value, cur);
    document.getElementById('kanbanWonTotal').innerText = formatMoney(kanban.totals.won_value, cur);

    const allDeals = [];
    const stages = kanban.stages || [];
    CRMState.stages = stages;

    board.innerHTML = stages.map((col) => {
      const deals = (col.deals || []).filter((d) =>
        !search || d.title.toLowerCase().includes(search.toLowerCase()) ||
        (d.company_detail && d.company_detail.name.toLowerCase().includes(search.toLowerCase()))
      );
      allDeals.push(...deals);
      const stageOpts = stages.map((st) =>
        `<option value="${st.id}" ${st.id === col.id ? 'selected' : ''}>${escapeHtml(st.name)}</option>`
      ).join('');

      return `
        <div class="w-72 shrink-0 bg-slate-100/90 rounded-2xl p-3 border border-slate-200 flex flex-col max-h-[70vh]"
             ondragover="event.preventDefault(); this.classList.add('ring-2','ring-brand-500')"
             ondragleave="this.classList.remove('ring-2','ring-brand-500')"
             ondrop="handleDealDrop(event, ${col.id}, '${col.stage_type}', this)">
          <div class="pb-2.5 mb-2.5 border-b border-slate-200">
            <div class="flex items-center justify-between">
              <span class="text-xs font-bold uppercase text-slate-700 flex items-center">
                <span class="w-2.5 h-2.5 rounded-full mr-2" style="background:${escapeHtml(col.color)}"></span>
                ${escapeHtml(col.name)}
              </span>
              <span class="text-[11px] font-bold px-2 py-0.5 rounded-full bg-white text-slate-700 shadow-2xs">${deals.length}</span>
            </div>
            <div class="flex justify-between text-[11px] text-slate-500 mt-1">
              <span>${formatMoney(col.total_value, cur)}</span>
              <span>Wtd: ${formatMoney(col.weighted_value, cur)}</span>
            </div>
          </div>
          <div class="space-y-2.5 overflow-y-auto flex-1 pr-0.5">
            ${deals.length === 0 ? '<p class="text-[11px] text-slate-400 text-center py-6">Drop deal here</p>' : deals.map((d) => `
              <div draggable="${!isViewer()}" ondragstart="event.dataTransfer.setData('text/plain', '${d.id}')"
                   onclick="openEntityDrawer('deal', ${d.id})"
                   class="bg-white p-3.5 rounded-xl border border-slate-200 shadow-2xs hover:shadow-md transition cursor-pointer space-y-2">
                <div class="flex justify-between items-start gap-2">
                  <h4 class="text-sm font-semibold text-slate-900 leading-snug">${escapeHtml(d.title)}</h4>
                  <span class="text-xs font-bold text-emerald-700 bg-emerald-50 px-2 py-0.5 rounded-md shrink-0">${formatMoney(d.amount, d.currency)}</span>
                </div>
                <p class="text-xs text-slate-500 truncate">${escapeHtml((d.company_detail && d.company_detail.name) || 'No company')} · ${d.probability}%</p>
                <div class="pt-2 border-t border-slate-100 flex items-center justify-between text-[11px] text-slate-400" onclick="event.stopPropagation()">
                  <span>${d.expected_close_date ? formatDate(d.expected_close_date) : 'No close date'}</span>
                  ${!isViewer() ? `
                    <div class="flex items-center space-x-1">
                      <select onchange="moveDealStage(${d.id}, Number(this.value))" class="text-[11px] bg-slate-50 border border-slate-200 rounded px-1 py-0.5 text-slate-700">
                        ${stageOpts}
                      </select>
                      <button onclick="openDealModal(${d.id})" class="text-slate-400 hover:text-brand-600 px-1"><i class="fa-solid fa-pen"></i></button>
                    </div>` : ''}
                </div>
              </div>`).join('')}
          </div>
        </div>`;
    }).join('');

    CRMState.deals = allDeals;
    const tbody = document.getElementById('dealsTableBody');
    if (allDeals.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="px-5 py-8 text-center text-xs text-slate-400">No deals found.</td></tr>';
    } else {
      tbody.innerHTML = allDeals.map((d) => `
        <tr class="hover:bg-slate-50 cursor-pointer" onclick="openEntityDrawer('deal', ${d.id})">
          <td class="px-5 py-3 font-semibold text-sm text-slate-900">${escapeHtml(d.title)}</td>
          <td class="px-5 py-3 text-xs text-slate-600">${escapeHtml((d.company_detail && d.company_detail.name) || '—')}</td>
          <td class="px-5 py-3"><span class="text-[11px] font-bold px-2 py-0.5 rounded-full bg-indigo-50 text-brand-700">${escapeHtml(d.stage_detail ? d.stage_detail.name : '')}</span></td>
          <td class="px-5 py-3 text-xs font-bold text-slate-900">${formatMoney(d.amount, d.currency)}</td>
          <td class="px-5 py-3 text-xs text-slate-500">${d.expected_close_date ? formatDate(d.expected_close_date) : '—'}</td>
          <td class="px-5 py-3 text-right" onclick="event.stopPropagation()">
            ${!isViewer() ? `
              <button onclick="openDealModal(${d.id})" class="text-slate-400 hover:text-brand-600 mr-2"><i class="fa-solid fa-pen"></i></button>
              <button onclick="deleteCrmEntity('deals', ${d.id}, loadDeals)" class="text-slate-400 hover:text-rose-600"><i class="fa-solid fa-trash"></i></button>
            ` : ''}
          </td>
        </tr>`).join('');
    }
  } catch (err) {
    board.innerHTML = `<div class="text-xs text-rose-500 p-4">${escapeHtml(err.message)}</div>`;
  }
}

async function handleDealDrop(e, stageId, stageType, colEl) {
  e.preventDefault();
  colEl.classList.remove('ring-2', 'ring-brand-500');
  if (isViewer()) return;
  const dealId = Number(e.dataTransfer.getData('text/plain'));
  if (!dealId) return;
  if (stageType === 'lost') {
    CRMState.pendingLostMove = { dealId, stageId };
    document.getElementById('lostReasonInput').value = '';
    openModal('lostReasonModal');
    return;
  }
  await moveDealStage(dealId, stageId);
}

async function handleConfirmLostMove(e) {
  e.preventDefault();
  if (!CRMState.pendingLostMove) return;
  const { dealId, stageId } = CRMState.pendingLostMove;
  const reason = document.getElementById('lostReasonInput').value.trim();
  CRMState.pendingLostMove = null;
  closeModal('lostReasonModal');
  await moveDealStage(dealId, stageId, reason);
}

async function moveDealStage(dealId, stageId, lostReason = '') {
  try {
    await apiRequest(`/api/crm/deals/${dealId}/move-stage/`, 'POST', {
      stage_id: stageId,
      lost_reason: lostReason,
    });
    showToast('Deal stage updated!', 'success');
    await loadDeals();
  } catch (err) {
    showToast(err.message, 'error');
    await loadDeals();
  }
}

async function openDealModal(dealId = null) {
  await Promise.all([populateCompanyDropdowns(), populateContactsAndStagesForForms()]);
  document.getElementById('dealForm').reset();
  document.getElementById('dealEditId').value = dealId || '';
  document.getElementById('dealModalTitle').innerText = dealId ? 'Edit Deal' : 'New Deal';
  let customVals = {};
  if (dealId) {
    const d = CRMState.deals.find((x) => x.id === dealId);
    if (d) {
      document.getElementById('dealTitleInput').value = d.title || '';
      document.getElementById('dealAmountInput').value = d.amount || '0';
      document.getElementById('dealStageSelect').value = d.stage || '';
      document.getElementById('dealCompanySelect').value = d.company || '';
      document.getElementById('dealContactSelect').value = d.primary_contact || '';
      document.getElementById('dealExpectedClose').value = d.expected_close_date || '';
      document.getElementById('dealAssignedTo').value = d.assigned_to_id || '';
      customVals = d.custom_fields || {};
    }
  }
  renderCustomFieldInputs('deal', 'dealCustomFieldsContainer', customVals);
  openModal('dealModal');
}

async function handleSaveDeal(e) {
  e.preventDefault();
  const id = document.getElementById('dealEditId').value;
  const compId = document.getElementById('dealCompanySelect').value;
  const contactId = document.getElementById('dealContactSelect').value;
  const assignedId = document.getElementById('dealAssignedTo').value;
  const payload = {
    title: document.getElementById('dealTitleInput').value.trim(),
    amount: Number(document.getElementById('dealAmountInput').value || 0),
    stage: Number(document.getElementById('dealStageSelect').value),
    company: compId ? Number(compId) : null,
    primary_contact: contactId ? Number(contactId) : null,
    expected_close_date: document.getElementById('dealExpectedClose').value || null,
    assigned_to_id: assignedId ? Number(assignedId) : null,
    custom_fields: collectCustomFieldValues('dealCustomFieldsContainer'),
  };
  try {
    if (id) {
      await apiRequest(`/api/crm/deals/${id}/`, 'PATCH', payload);
      showToast('Deal updated.', 'success');
    } else {
      await apiRequest('/api/crm/deals/', 'POST', payload);
      showToast('Deal created.', 'success');
    }
    closeModal('dealModal');
    await loadDeals();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== ACTIVITIES & TASKS ====================
async function loadActivitiesAndTasks() {
  const actList = document.getElementById('activitiesListContainer');
  const taskList = document.getElementById('tasksListContainer');
  actList.innerHTML = '<p class="text-xs text-slate-400">Loading activities...</p>';
  taskList.innerHTML = '<p class="text-xs text-slate-400">Loading tasks...</p>';
  try {
    const taskFilter = document.getElementById('crmTaskFilter')?.value || 'all';
    let taskUrl = '/api/crm/tasks/';
    if (taskFilter === 'overdue') taskUrl += '?overdue=true';
    else if (taskFilter === 'open') taskUrl += '?status=todo';
    else if (taskFilter === 'completed') taskUrl += '?status=completed';

    const [actData, taskData] = await Promise.all([
      apiRequest('/api/crm/activities/'),
      apiRequest(taskUrl),
    ]);
    const acts = actData.results || actData || [];
    const tasks = taskData.results || taskData || [];
    CRMState.activities = acts;
    CRMState.tasks = tasks;

    if (acts.length === 0) {
      actList.innerHTML = '<p class="text-xs text-slate-400 py-8 text-center">No logged activities yet.</p>';
    } else {
      actList.innerHTML = acts.map((a) => `
        <div class="p-3.5 rounded-xl border border-slate-200 bg-white flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center space-x-2">
              <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-indigo-50 text-brand-700">${escapeHtml(a.activity_type)}</span>
              <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${a.status === 'completed' ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}">${escapeHtml(a.status)}</span>
            </div>
            <h4 class="text-sm font-semibold text-slate-900 mt-1">${escapeHtml(a.subject)}</h4>
            ${a.description ? `<p class="text-xs text-slate-500 mt-0.5">${escapeHtml(a.description)}</p>` : ''}
            <p class="text-[11px] text-slate-400 mt-1">${formatDateTime(a.scheduled_at || a.created_at)}</p>
          </div>
          ${!isViewer() && a.status !== 'completed' ? `
            <button onclick="completeCrmActivity(${a.id})" class="text-xs font-semibold px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 hover:bg-emerald-100 shrink-0">Complete</button>
          ` : ''}
        </div>`).join('');
    }

    if (tasks.length === 0) {
      taskList.innerHTML = '<p class="text-xs text-slate-400 py-8 text-center">No CRM tasks match this filter.</p>';
    } else {
      const pBadge = { urgent: 'bg-rose-50 text-rose-700', high: 'bg-amber-50 text-amber-700', medium: 'bg-indigo-50 text-brand-700', low: 'bg-slate-100 text-slate-600' };
      taskList.innerHTML = tasks.map((t) => `
        <div class="p-3.5 rounded-xl border border-slate-200 bg-white flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center space-x-2">
              <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${pBadge[t.priority] || pBadge.medium}">${escapeHtml(t.priority)}</span>
              <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${t.status === 'completed' ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}">${escapeHtml(t.status)}</span>
            </div>
            <h4 class="text-sm font-semibold text-slate-900 mt-1 ${t.status === 'completed' ? 'line-through text-slate-400' : ''}">${escapeHtml(t.title)}</h4>
            <p class="text-[11px] text-slate-400 mt-1">Due: ${formatDateTime(t.due_at)}${t.reminder_at ? ` · Reminder: ${formatDateTime(t.reminder_at)}` : ''}</p>
          </div>
          <div class="flex items-center space-x-1.5 shrink-0">
            ${!isViewer() && t.status !== 'completed' ? `<button onclick="completeCrmTask(${t.id})" title="Mark Completed" class="text-xs font-semibold px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 hover:bg-emerald-100"><i class="fa-solid fa-check"></i></button>` : ''}
            ${!isViewer() ? `<button onclick="deleteCrmEntity('tasks', ${t.id}, loadActivitiesAndTasks)" class="text-slate-400 hover:text-rose-600 px-1"><i class="fa-solid fa-trash text-xs"></i></button>` : ''}
          </div>
        </div>`).join('');
    }
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function openActivityModal() {
  await populateContactsAndStagesForForms();
  document.getElementById('activityForm').reset();
  openModal('activityModal');
}

async function handleSaveActivity(e) {
  e.preventDefault();
  const contactId = document.getElementById('actContactSelect').value;
  const assignedId = document.getElementById('actAssignedTo').value;
  const sched = document.getElementById('actScheduledAt').value;
  const payload = {
    activity_type: document.getElementById('actType').value,
    subject: document.getElementById('actSubject').value.trim(),
    description: document.getElementById('actDescription').value.trim(),
    status: document.getElementById('actStatus').value,
    scheduled_at: sched ? new Date(sched).toISOString() : null,
    contact: contactId ? Number(contactId) : null,
    assigned_to_id: assignedId ? Number(assignedId) : null,
  };
  try {
    await apiRequest('/api/crm/activities/', 'POST', payload);
    closeModal('activityModal');
    showToast('Activity logged.', 'success');
    await loadActivitiesAndTasks();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function completeCrmActivity(id) {
  try {
    await apiRequest(`/api/crm/activities/${id}/complete/`, 'POST', {});
    showToast('Activity completed.', 'success');
    await loadActivitiesAndTasks();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function openCrmTaskModal() {
  await populateContactsAndStagesForForms();
  document.getElementById('crmTaskForm').reset();
  openModal('crmTaskModal');
}

async function handleSaveCrmTask(e) {
  e.preventDefault();
  const contactId = document.getElementById('taskContactSelect').value;
  const assignedId = document.getElementById('taskAssignedTo').value;
  const due = document.getElementById('crmTaskDueAt').value;
  const rem = document.getElementById('crmTaskReminderAt').value;
  const payload = {
    title: document.getElementById('crmTaskTitle').value.trim(),
    description: document.getElementById('crmTaskDesc').value.trim(),
    priority: document.getElementById('crmTaskPriority').value,
    due_at: due ? new Date(due).toISOString() : null,
    reminder_at: rem ? new Date(rem).toISOString() : null,
    contact: contactId ? Number(contactId) : null,
    assigned_to_id: assignedId ? Number(assignedId) : null,
  };
  try {
    await apiRequest('/api/crm/tasks/', 'POST', payload);
    closeModal('crmTaskModal');
    showToast('Task created.', 'success');
    await loadActivitiesAndTasks();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function completeCrmTask(id) {
  try {
    await apiRequest(`/api/crm/tasks/${id}/complete/`, 'POST', {});
    showToast('Task marked completed.', 'success');
    await loadActivitiesAndTasks();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// ==================== SHARED DELETE & PAGINATION ====================
async function deleteCrmEntity(resource, id, reloadFn) {
  if (!confirm('Are you sure you want to delete this record?')) return;
  try {
    await apiRequest(`/api/crm/${resource}/${id}/`, 'DELETE');
    showToast('Record deleted.', 'info');
    if (reloadFn) await reloadFn();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

function renderPaginationControls(containerId, data, onPageChange) {
  const el = document.getElementById(containerId);
  if (!el) return;
  if (!data || (!data.next && !data.previous)) {
    el.innerHTML = data && data.count !== undefined ? `<span class="text-xs text-slate-400">Total: ${data.count}</span>` : '';
    return;
  }
  const hasPrev = Boolean(data.previous);
  const hasNext = Boolean(data.next);
  el.innerHTML = `
    <span class="text-xs text-slate-500">Total: ${data.count}</span>
    <div class="space-x-2">
      <button ${!hasPrev ? 'disabled' : ''} onclick="(${onPageChange.name})(${Math.max(1, (CRMState[containerId.replace('Pagination', 'Page')] || 1) - 1)})" class="px-2.5 py-1 text-xs border rounded-lg ${hasPrev ? 'hover:bg-slate-50 text-slate-700' : 'text-slate-300 cursor-not-allowed'}">Prev</button>
      <button ${!hasNext ? 'disabled' : ''} onclick="(${onPageChange.name})(${(CRMState[containerId.replace('Pagination', 'Page')] || 1) + 1})" class="px-2.5 py-1 text-xs border rounded-lg ${hasNext ? 'hover:bg-slate-50 text-slate-700' : 'text-slate-300 cursor-not-allowed'}">Next</button>
    </div>`;
}

// ==================== SLIDE-OVER ENTITY DETAIL DRAWER ====================
async function openEntityDrawer(entityType, entityId) {
  CRMState.drawerEntity = { entityType, entityId };
  const drawer = document.getElementById('entityDetailDrawer');
  const body = document.getElementById('drawerContentBody');
  const title = document.getElementById('drawerTitle');
  const subtitle = document.getElementById('drawerSubtitle');
  drawer.classList.remove('hidden');
  body.innerHTML = '<p class="text-xs text-slate-400">Loading record details & timeline...</p>';

  const endpointMap = { contact: 'contacts', company: 'companies', lead: 'leads', deal: 'deals' };
  try {
    const [detail, timelineRes] = await Promise.all([
      apiRequest(`/api/crm/${endpointMap[entityType]}/${entityId}/`),
      apiRequest(`/api/crm/timeline/?entity_type=${entityType}&entity_id=${entityId}`),
    ]);
    title.innerText = detail.full_name || detail.name || detail.title || `${entityType} #${entityId}`;
    subtitle.innerText = `${entityType.toUpperCase()} #${entityId} · Created ${formatDate(detail.created_at)}`;

    const metaPairs = [];
    if (detail.email) metaPairs.push(['Email', detail.email]);
    if (detail.phone) metaPairs.push(['Phone', detail.phone]);
    if (detail.domain) metaPairs.push(['Domain', detail.domain]);
    if (detail.industry) metaPairs.push(['Industry', detail.industry]);
    if (detail.job_title) metaPairs.push(['Title', detail.job_title]);
    if (detail.lifecycle_stage) metaPairs.push(['Lifecycle', detail.lifecycle_stage]);
    if (detail.status) metaPairs.push(['Status', detail.status]);
    if (detail.score !== undefined) metaPairs.push(['Score', `${detail.score}/100`]);
    if (detail.amount !== undefined) metaPairs.push(['Deal Value', formatMoney(detail.amount, detail.currency)]);
    if (detail.stage_detail) metaPairs.push(['Stage', `${detail.stage_detail.name} (${detail.probability}%)`]);

    const cfEntries = Object.entries(detail.custom_fields || {});
    const timeline = timelineRes.results || [];

    body.innerHTML = `
      <div class="grid grid-cols-2 gap-3 bg-slate-50 p-4 rounded-xl border border-slate-200">
        ${metaPairs.map(([k, v]) => `<div><span class="text-[10px] font-bold uppercase text-slate-400">${escapeHtml(k)}</span><p class="text-xs font-semibold text-slate-800 break-words">${escapeHtml(v)}</p></div>`).join('')}
      </div>
      ${cfEntries.length > 0 ? `
        <div class="bg-white p-4 rounded-xl border border-slate-200">
          <h4 class="text-xs font-bold uppercase text-slate-400 mb-2">Custom Attributes</h4>
          <div class="grid grid-cols-2 gap-2 text-xs">
            ${cfEntries.map(([k, v]) => `<div><span class="text-slate-400">${escapeHtml(k)}:</span> <span class="font-semibold text-slate-800">${escapeHtml(String(v))}</span></div>`).join('')}
          </div>
        </div>` : ''}
      ${!isViewer() ? `
        <form onsubmit="handleAddDrawerNote(event)" class="bg-white p-4 rounded-xl border border-slate-200 space-y-2">
          <h4 class="text-xs font-bold uppercase text-slate-400">Add Note</h4>
          <textarea id="drawerNoteInput" rows="2" required placeholder="Log meeting notes or next steps..." class="w-full px-3 py-2 border border-slate-300 rounded-lg text-xs focus:ring-2 focus:ring-brand-500"></textarea>
          <div class="flex items-center justify-between">
            <label class="flex items-center space-x-1.5 text-xs text-slate-600"><input type="checkbox" id="drawerNotePin"> <span>Pin note</span></label>
            <button type="submit" class="px-3 py-1.5 bg-brand-600 text-white text-xs font-semibold rounded-lg hover:bg-brand-700">Save Note</button>
          </div>
        </form>` : ''}
      <div id="drawerAiPanel"></div>
      <div>
        <h4 class="text-xs font-bold uppercase text-slate-400 mb-2">Unified Activity Timeline (${timeline.length})</h4>
        <div class="space-y-2.5">
          ${timeline.length === 0 ? '<p class="text-xs text-slate-400">No notes, activities, or tasks recorded yet.</p>' : timeline.map((ev) => {
            if (ev.item_type === 'note') {
              return `<div class="p-3 rounded-xl border ${ev.data.is_pinned ? 'border-amber-200 bg-amber-50/40' : 'border-slate-200 bg-white'}">
                <div class="flex justify-between text-[10px] text-slate-400 mb-1">
                  <span class="font-bold uppercase text-amber-700">${ev.data.is_pinned ? 'Pinned Note' : 'Note'}</span>
                  <span>${formatDateTime(ev.timestamp)}</span>
                </div>
                <p class="text-xs text-slate-800 whitespace-pre-wrap">${escapeHtml(ev.data.content)}</p>
              </div>`;
            }
            if (ev.item_type === 'activity') {
              return `<div class="p-3 rounded-xl border border-slate-200 bg-white">
                <div class="flex justify-between text-[10px] text-slate-400 mb-1">
                  <span class="font-bold uppercase text-brand-700">${escapeHtml(ev.data.activity_type)} · ${escapeHtml(ev.data.status)}</span>
                  <span>${formatDateTime(ev.timestamp)}</span>
                </div>
                <p class="text-xs font-semibold text-slate-900">${escapeHtml(ev.data.subject)}</p>
              </div>`;
            }
            if (ev.item_type === 'task') {
              return `<div class="p-3 rounded-xl border border-slate-200 bg-white">
                <div class="flex justify-between text-[10px] text-slate-400 mb-1">
                  <span class="font-bold uppercase text-emerald-700">Task · ${escapeHtml(ev.data.status)}</span>
                  <span>${formatDateTime(ev.timestamp)}</span>
                </div>
                <p class="text-xs font-semibold text-slate-900">${escapeHtml(ev.data.title)}</p>
              </div>`;
            }
            return `<div class="p-2.5 rounded-lg bg-slate-50 border border-slate-100 text-[11px] text-slate-500">
              <span class="font-mono text-slate-700">${escapeHtml(ev.data.action)}</span> by ${escapeHtml(ev.data.actor)} · ${formatDateTime(ev.timestamp)}
            </div>`;
          }).join('')}
        </div>
      </div>`;
    if (typeof loadEntityDrawerAiPanel === 'function') {
      loadEntityDrawerAiPanel(entityType, entityId);
    }
  } catch (err) {
    body.innerHTML = `<p class="text-xs text-rose-500">${escapeHtml(err.message)}</p>`;
  }
}

function closeEntityDrawer() {
  document.getElementById('entityDetailDrawer').classList.add('hidden');
}

async function handleAddDrawerNote(e) {
  e.preventDefault();
  if (!CRMState.drawerEntity) return;
  const { entityType, entityId } = CRMState.drawerEntity;
  const payload = {
    content: document.getElementById('drawerNoteInput').value.trim(),
    is_pinned: document.getElementById('drawerNotePin').checked,
    [entityType]: entityId,
  };
  try {
    await apiRequest('/api/crm/notes/', 'POST', payload);
    showToast('Note added.', 'success');
    await openEntityDrawer(entityType, entityId);
  } catch (err) {
    showToast(err.message, 'error');
  }
}

window.addEventListener('DOMContentLoaded', initCrmApp);

/* SaaSForge CRM — Core API Client, Auth, Org Context, UI Helpers & Global Search */

const CRMState = {
  authToken: localStorage.getItem('token') || '',
  refreshToken: localStorage.getItem('refreshToken') || '',
  username: localStorage.getItem('username') || '',
  organizations: [],
  orgSlug: localStorage.getItem('activeOrg') || '',
  role: 'MEMBER',
  activeSection: 'dashboard',
  members: [],
  companies: [],
  contacts: [],
  leads: [],
  stages: [],
  deals: [],
  activities: [],
  tasks: [],
  customFields: [],
  crmSettings: null,
  drawerEntity: null,
  pendingLostMove: null,
  contactsPage: 1,
  companiesPage: 1,
  leadsPage: 1,
  dealsPage: 1,
  dealsViewMode: 'kanban',
};

function isViewer() {
  return (CRMState.role || '').toUpperCase() === 'VIEWER';
}

function isAdminOrOwner() {
  const r = (CRMState.role || '').toUpperCase();
  return r === 'ADMIN' || r === 'OWNER';
}

function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatMoney(val, currency = 'USD') {
  const num = Number(val || 0);
  try {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: currency || 'USD',
      maximumFractionDigits: 2,
    }).format(num);
  } catch (_) {
    return `${currency || 'USD'} ${num.toFixed(2)}`;
  }
}

function formatDate(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function showToast(message, type = 'info') {
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const toast = document.createElement('div');
  const styles = {
    success: 'bg-emerald-600 text-white border-emerald-700',
    error: 'bg-rose-600 text-white border-rose-700',
    warning: 'bg-amber-500 text-white border-amber-600',
    info: 'bg-slate-800 text-white border-slate-900',
  };
  const icons = {
    success: 'fa-circle-check',
    error: 'fa-circle-exclamation',
    warning: 'fa-triangle-exclamation',
    info: 'fa-circle-info',
  };
  toast.className = `${styles[type] || styles.info} border px-4 py-3 rounded-xl shadow-lg text-sm font-medium flex items-center space-x-2.5 max-w-md transition-all`;
  toast.innerHTML = `<i class="fa-solid ${icons[type] || icons.info}"></i><span class="break-words">${escapeHtml(message)}</span>`;
  container.appendChild(toast);
  setTimeout(() => {
    toast.classList.add('opacity-0');
    setTimeout(() => toast.remove(), 250);
  }, 4200);
}

function extractApiError(data, fallback = 'Request failed') {
  if (!data || typeof data !== 'object') return fallback;
  if (typeof data.detail === 'string') return data.detail;
  if (Array.isArray(data.non_field_errors) && data.non_field_errors.length) {
    return data.non_field_errors.join(' ');
  }
  const parts = [];
  Object.entries(data).forEach(([k, v]) => {
    if (Array.isArray(v)) {
      parts.push(`${k}: ${v.join(', ')}`);
    } else if (v && typeof v === 'object') {
      parts.push(`${k}: ${extractApiError(v, '')}`);
    } else if (v !== undefined && v !== null) {
      parts.push(`${k}: ${v}`);
    }
  });
  return parts.join(' | ') || fallback;
}

async function apiRequest(endpoint, method = 'GET', body = null, requireOrg = true) {
  const headers = {};
  if (!(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
  }
  if (CRMState.authToken) {
    headers['Authorization'] = `Bearer ${CRMState.authToken}`;
  }
  if (requireOrg) {
    if (!CRMState.orgSlug) {
      openModal('createOrgModal');
      throw new Error('Please create or select an organization workspace first.');
    }
    headers['X-Organization'] = CRMState.orgSlug;
  }

  const options = { method, headers };
  if (body !== null && body !== undefined) {
    options.body = body instanceof FormData ? body : JSON.stringify(body);
  }

  const response = await fetch(endpoint, options);
  if (response.status === 401) {
    logoutCrm(true);
    throw new Error('Authentication expired. Please sign in again.');
  }
  if (response.status === 204) {
    return null;
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(extractApiError(data, `Request failed (${response.status})`));
  }
  return data;
}

async function downloadCsvEndpoint(endpoint, filename) {
  const headers = {};
  if (CRMState.authToken) headers['Authorization'] = `Bearer ${CRMState.authToken}`;
  if (CRMState.orgSlug) headers['X-Organization'] = CRMState.orgSlug;

  const response = await fetch(endpoint, { method: 'GET', headers });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(extractApiError(data, 'Export failed'));
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
}

function openModal(id) {
  const el = document.getElementById(id);
  if (el) el.classList.remove('hidden');
}

function closeModal(id) {
  const el = document.getElementById(id);
  if (el) el.classList.add('hidden');
}

function toggleMobileSidebar(forceOpen = null) {
  const sidebar = document.getElementById('crmSidebar');
  const backdrop = document.getElementById('sidebarBackdrop');
  if (!sidebar || !backdrop) return;
  const open = forceOpen !== null ? forceOpen : sidebar.classList.contains('-translate-x-full');
  if (open) {
    sidebar.classList.remove('-translate-x-full');
    backdrop.classList.remove('hidden');
  } else {
    sidebar.classList.add('-translate-x-full');
    backdrop.classList.add('hidden');
  }
}

function openAuthModal(mode = 'login') {
  openModal('authModal');
  const loginForm = document.getElementById('loginForm');
  const registerForm = document.getElementById('registerForm');
  const title = document.getElementById('authModalTitle');
  if (mode === 'register') {
    title.innerText = 'Create SaaSForge CRM Account';
    loginForm.classList.add('hidden');
    registerForm.classList.remove('hidden');
  } else {
    title.innerText = 'Sign In to SaaSForge CRM';
    loginForm.classList.remove('hidden');
    registerForm.classList.add('hidden');
  }
}

async function handleCrmLogin(e) {
  e.preventDefault();
  const username = document.getElementById('loginUsername').value.trim();
  const password = document.getElementById('loginPassword').value;
  try {
    const res = await apiRequest('/api/auth/token/', 'POST', { username, password }, false);
    CRMState.authToken = res.access;
    CRMState.refreshToken = res.refresh || '';
    CRMState.username = username;
    localStorage.setItem('token', CRMState.authToken);
    if (CRMState.refreshToken) localStorage.setItem('refreshToken', CRMState.refreshToken);
    localStorage.setItem('username', username);
    closeModal('authModal');
    showToast(`Welcome back, ${username}!`, 'success');
    initCrmApp();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function handleCrmRegister(e) {
  e.preventDefault();
  const username = document.getElementById('regUsername').value.trim();
  const email = document.getElementById('regEmail').value.trim();
  const password = document.getElementById('regPassword').value;
  try {
    await apiRequest('/api/auth/register/', 'POST', { username, email, password }, false);
    const tokenRes = await apiRequest('/api/auth/token/', 'POST', { username, password }, false);
    CRMState.authToken = tokenRes.access;
    CRMState.refreshToken = tokenRes.refresh || '';
    CRMState.username = username;
    localStorage.setItem('token', CRMState.authToken);
    if (CRMState.refreshToken) localStorage.setItem('refreshToken', CRMState.refreshToken);
    localStorage.setItem('username', username);
    closeModal('authModal');
    showToast('Account created and signed in!', 'success');
    initCrmApp();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

function logoutCrm(silent = false) {
  CRMState.authToken = '';
  CRMState.refreshToken = '';
  CRMState.username = '';
  CRMState.orgSlug = '';
  localStorage.removeItem('token');
  localStorage.removeItem('refreshToken');
  localStorage.removeItem('username');
  localStorage.removeItem('activeOrg');
  renderAuthVisibility();
  if (!silent) showToast('Signed out.', 'info');
}

function renderAuthVisibility() {
  const authed = Boolean(CRMState.authToken);
  document.getElementById('unauthHero').classList.toggle('hidden', authed);
  document.getElementById('crmWorkspace').classList.toggle('hidden', !authed);
  document.getElementById('unauthNavButtons').classList.toggle('hidden', authed);
  document.getElementById('authNavControls').classList.toggle('hidden', !authed);
  document.getElementById('crmChatbotRoot')?.classList.toggle('hidden', !authed);
  if (authed) {
    document.getElementById('navUsername').innerText = CRMState.username || 'User';
  }
}

async function loadOrganizations() {
  const orgs = await apiRequest('/api/organizations/', 'GET', null, false);
  CRMState.organizations = orgs.results || orgs || [];
  const select = document.getElementById('activeOrgSelect');
  select.innerHTML = '';

  if (CRMState.organizations.length === 0) {
    CRMState.orgSlug = '';
    localStorage.removeItem('activeOrg');
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'Create organization...';
    select.appendChild(opt);
    openModal('createOrgModal');
    return;
  }

  let matched = false;
  CRMState.organizations.forEach((o) => {
    const opt = document.createElement('option');
    opt.value = o.slug;
    opt.textContent = o.name;
    if (o.slug === CRMState.orgSlug) {
      opt.selected = true;
      matched = true;
      CRMState.role = o.role;
    }
    select.appendChild(opt);
  });

  if (!matched) {
    CRMState.orgSlug = CRMState.organizations[0].slug;
    CRMState.role = CRMState.organizations[0].role;
    localStorage.setItem('activeOrg', CRMState.orgSlug);
    select.value = CRMState.orgSlug;
  }

  updateRbacUi();
  await bootstrapOrgContext();
}

function switchOrganization(slug) {
  CRMState.orgSlug = slug;
  localStorage.setItem('activeOrg', slug);
  const org = CRMState.organizations.find((o) => o.slug === slug);
  if (org) CRMState.role = org.role;
  updateRbacUi();
  showToast(`Switched workspace to ${org ? org.name : slug}`, 'info');
  bootstrapOrgContext();
}

async function handleCreateOrganization(e) {
  e.preventDefault();
  const name = document.getElementById('newOrgName').value.trim();
  const btn = document.getElementById('btnSubmitOrg');
  btn.disabled = true;
  btn.innerText = 'Provisioning Tenant DB...';
  try {
    const org = await apiRequest('/api/organizations/', 'POST', { name }, false);
    closeModal('createOrgModal');
    document.getElementById('newOrgName').value = '';
    CRMState.orgSlug = org.slug;
    localStorage.setItem('activeOrg', org.slug);
    showToast(`Organization '${name}' provisioned!`, 'success');
    await loadOrganizations();
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
    btn.innerText = 'Provision Organization';
  }
}

function updateRbacUi() {
  const badge = document.getElementById('userRoleText');
  if (badge) badge.innerText = (CRMState.role || 'MEMBER').toUpperCase();
  const viewer = isViewer();
  const admin = isAdminOrOwner();
  document.querySelectorAll('.crm-write-btn').forEach((el) => {
    el.classList.toggle('hidden', viewer);
  });
  document.querySelectorAll('.crm-admin-only').forEach((el) => {
    el.classList.toggle('hidden', !admin);
  });
  const viewerBanner = document.getElementById('viewerReadOnlyBanner');
  if (viewerBanner) viewerBanner.classList.toggle('hidden', !viewer);
}

let searchDebounceTimer = null;
function handleGlobalSearchInput(val) {
  clearTimeout(searchDebounceTimer);
  const dropdown = document.getElementById('globalSearchDropdown');
  const q = (val || '').trim();
  if (!q) {
    dropdown.classList.add('hidden');
    return;
  }
  searchDebounceTimer = setTimeout(async () => {
    try {
      const data = await apiRequest(`/api/crm/search/?q=${encodeURIComponent(q)}`);
      renderGlobalSearchResults(data);
    } catch (_) {
      dropdown.classList.add('hidden');
    }
  }, 220);
}

function renderGlobalSearchResults(data) {
  const dropdown = document.getElementById('globalSearchDropdown');
  const sections = [
    { key: 'contacts', label: 'Contacts', icon: 'fa-address-book', tab: 'contacts', type: 'contact' },
    { key: 'companies', label: 'Companies', icon: 'fa-building', tab: 'companies', type: 'company' },
    { key: 'leads', label: 'Leads', icon: 'fa-bullseye', tab: 'leads', type: 'lead' },
    { key: 'deals', label: 'Deals', icon: 'fa-handshake', tab: 'deals', type: 'deal' },
    { key: 'tasks', label: 'Tasks', icon: 'fa-list-check', tab: 'activities', type: 'task' },
  ];
  let html = '';
  sections.forEach((sec) => {
    const items = data[sec.key] || [];
    if (items.length > 0) {
      html += `<div class="px-3 pt-2 pb-1 text-[10px] font-bold uppercase tracking-wider text-slate-400">${sec.label}</div>`;
      items.forEach((item) => {
        html += `
          <button type="button" onclick="jumpToSearchResult('${sec.tab}', '${sec.type}', ${item.id})"
            class="w-full text-left px-3 py-2 hover:bg-slate-50 flex items-center justify-between text-xs border-b border-slate-50">
            <span class="font-semibold text-slate-800 truncate"><i class="fa-solid ${sec.icon} text-brand-600 mr-2"></i>${escapeHtml(item.title)}</span>
            <span class="text-slate-400 ml-2 truncate max-w-[140px]">${escapeHtml(item.subtitle || '')}</span>
          </button>`;
      });
    }
  });
  if (!html) {
    html = '<div class="px-4 py-4 text-xs text-slate-400 text-center">No matching CRM records found.</div>';
  }
  dropdown.innerHTML = html;
  dropdown.classList.remove('hidden');
}

function jumpToSearchResult(tab, entityType, entityId) {
  document.getElementById('globalSearchDropdown').classList.add('hidden');
  switchSection(tab);
  if (entityType !== 'task' && typeof openEntityDrawer === 'function') {
    openEntityDrawer(entityType, entityId);
  }
}

document.addEventListener('click', (e) => {
  const box = document.getElementById('globalSearchWrapper');
  const dropdown = document.getElementById('globalSearchDropdown');
  if (box && dropdown && !box.contains(e.target)) {
    dropdown.classList.add('hidden');
  }
});

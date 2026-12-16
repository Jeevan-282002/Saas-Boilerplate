/* SaaSForge AI CRM — Unified Intelligence Dashboard, Health, Memory, Agent, Meetings & NL Workflows */

async function loadAiSection(section) {
  if (section === 'ai-dashboard') await renderAiDashboardSection();
  else if (section === 'ai-agent') await renderAiAgentSection();
  else if (section === 'ai-meetings') await renderAiMeetingsSection();
  else if (section === 'ai-workflows') await renderAiWorkflowsSection();
}

function riskBadgeHtml(level) {
  const map = {
    healthy: 'bg-emerald-50 text-emerald-700 border-emerald-200',
    watch: 'bg-amber-50 text-amber-700 border-amber-200',
    at_risk: 'bg-orange-50 text-orange-700 border-orange-200',
    critical: 'bg-rose-50 text-rose-700 border-rose-200',
  };
  const cls = map[level] || 'bg-slate-100 text-slate-700 border-slate-200';
  return `<span class="px-2 py-0.5 rounded-full border text-[10px] font-bold uppercase ${cls}">${escapeHtml((level || 'unknown').replace('_', ' '))}</span>`;
}

async function renderAiDashboardSection() {
  const root = document.getElementById('aiDashboardRoot');
  if (!root) return;
  root.innerHTML = '<p class="text-xs text-slate-400">Loading AI Command Center...</p>';
  try {
    const [dash, healthRes] = await Promise.all([
      apiRequest('/api/crm/ai/dashboard/'),
      apiRequest('/api/crm/ai/health-scores/').catch(() => ({ results: [] })),
    ]);
    const healthList = healthRes.results || healthRes || [];
    const usage = dash.usage || {};
    const cfg = dash.settings || {};
    const riskCounts = (dash.health && dash.health.risk_counts) || {};
    const providerMode = dash.provider_mode || usage.provider_mode || 'mock';
    const modeBadge = providerMode === 'live'
      ? '<span class="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px] font-bold uppercase">Live Gemini</span>'
      : '<span class="px-2 py-0.5 rounded-full bg-amber-50 text-amber-700 border border-amber-200 text-[10px] font-bold uppercase">Offline / Mock Mode</span>';
    const canWrite = !isViewer();
    const canAdmin = isAdminOrOwner();

    root.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 class="text-2xl font-extrabold text-slate-900 flex items-center gap-2">
            <i class="fa-solid fa-wand-magic-sparkles text-brand-600"></i>
            <span>AI Command Center</span>
            ${modeBadge}
          </h1>
          <p class="text-xs text-slate-500">Gemini intelligence health, customer memory, token budgets, and active automation telemetry.</p>
        </div>
        ${canWrite ? `<button type="button" onclick="triggerHealthRecompute()" class="px-4 py-2 bg-brand-600 hover:bg-brand-700 text-white text-xs font-semibold rounded-xl shadow-sm">
          <i class="fa-solid fa-heart-pulse mr-1.5"></i>Recompute Health Scores
        </button>` : ''}
      </div>

      <div class="grid grid-cols-2 lg:grid-cols-5 gap-4">
        <div class="bg-white p-4 rounded-2xl border border-slate-200 shadow-2xs">
          <p class="text-[11px] font-bold uppercase text-slate-400">Avg Health Score</p>
          <h3 class="text-2xl font-extrabold text-slate-900 mt-1">${dash.health?.avg_score ?? '—'}<span class="text-xs font-medium text-slate-400">/100</span></h3>
          <p class="text-[11px] text-rose-600 mt-0.5">${(riskCounts.at_risk || 0) + (riskCounts.critical || 0)} at-risk/critical</p>
        </div>
        <div class="bg-white p-4 rounded-2xl border border-slate-200 shadow-2xs">
          <p class="text-[11px] font-bold uppercase text-slate-400">Memory Vectors</p>
          <h3 class="text-2xl font-extrabold text-slate-900 mt-1">${dash.memory?.total_entries ?? 0}</h3>
          <p class="text-[11px] text-slate-400">${dash.memory?.summaries_count ?? 0} chat summaries</p>
        </div>
        <div class="bg-white p-4 rounded-2xl border border-slate-200 shadow-2xs">
          <p class="text-[11px] font-bold uppercase text-slate-400">Agent Queue</p>
          <h3 class="text-2xl font-extrabold text-brand-700 mt-1">${dash.agent?.pending_proposals_count ?? 0}</h3>
          <p class="text-[11px] text-emerald-600">${dash.agent?.executed_proposals_count ?? 0} executed · ${dash.agent?.hot_leads_count ?? 0} hot leads</p>
        </div>
        <div class="bg-white p-4 rounded-2xl border border-slate-200 shadow-2xs">
          <p class="text-[11px] font-bold uppercase text-slate-400">AI Workflows</p>
          <h3 class="text-2xl font-extrabold text-slate-900 mt-1">${dash.workflows?.active_rules ?? 0}<span class="text-xs font-medium text-slate-400">/${dash.workflows?.total_rules ?? 0}</span></h3>
          <p class="text-[11px] text-slate-400">${dash.workflows?.total_runs ?? 0} total runs</p>
        </div>
        <div class="bg-white p-4 rounded-2xl border border-slate-200 shadow-2xs col-span-2 lg:col-span-1">
          <p class="text-[11px] font-bold uppercase text-slate-400">Monthly AI Tokens</p>
          <h3 class="text-2xl font-extrabold text-slate-900 mt-1">${Number(usage.total_tokens || 0).toLocaleString()}</h3>
          <p class="text-[11px] text-slate-500">${usage.requests_count || 0} calls · $${escapeHtml(usage.estimated_cost_usd || '0.00')}</p>
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div class="lg:col-span-2 bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-4">
          <div class="flex items-center justify-between">
            <h3 class="text-sm font-bold text-slate-900">Relationship Health &amp; Risk Radar</h3>
            <span class="text-[11px] text-slate-400">${healthList.length} tracked records</span>
          </div>
          ${healthList.length === 0
            ? '<p class="text-xs text-slate-400 py-4">No health scores computed yet. Click "Recompute Health Scores" above.</p>'
            : `<div class="overflow-x-auto"><table class="w-full text-xs text-left">
                <thead class="text-[10px] uppercase text-slate-400 border-b border-slate-100">
                  <tr><th class="py-2 pr-3">Entity</th><th class="py-2 pr-3">Score</th><th class="py-2 pr-3">Risk</th><th class="py-2">Recommended Action</th></tr>
                </thead>
                <tbody class="divide-y divide-slate-100">
                  ${healthList.slice(0, 10).map((h) => `
                    <tr>
                      <td class="py-2.5 pr-3 font-semibold text-slate-800">${escapeHtml(h.entity_label || h.entity_type)} <span class="text-[10px] text-slate-400 uppercase">${escapeHtml(h.entity_type)}</span></td>
                      <td class="py-2.5 pr-3 font-bold">${h.score}/100</td>
                      <td class="py-2.5 pr-3">${riskBadgeHtml(h.risk_level)}</td>
                      <td class="py-2.5 text-slate-600">${escapeHtml((h.recommended_actions || [])[0] || h.ai_summary || '—')}</td>
                    </tr>`).join('')}
                </tbody>
              </table></div>`}
        </div>

        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-4">
          <h3 class="text-sm font-bold text-slate-900">Semantic Customer Memory Search</h3>
          <form onsubmit="handleAiMemorySearch(event)" class="flex gap-2">
            <input id="aiMemSearchInput" required placeholder="e.g. SOC2 compliance, pricing..." class="flex-1 px-3 py-2 border border-slate-300 rounded-xl text-xs">
            <button type="submit" class="px-3.5 py-2 bg-slate-900 text-white text-xs font-semibold rounded-xl">Search</button>
          </form>
          <div id="aiMemSearchResults" class="space-y-2 text-xs text-slate-500">Enter a topic to search indexed notes, meetings, and activities.</div>
        </div>
      </div>

      <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
        <div class="flex items-center justify-between">
          <div>
            <h3 class="text-sm font-bold text-slate-900">AI Governance, Budgets &amp; Safety Policy</h3>
            <p class="text-[11px] text-slate-400">Model: ${escapeHtml(cfg.default_model || 'gemini-2.5-flash')} · Reasoning: ${escapeHtml(cfg.reasoning_model || 'gemini-2.5-pro')}</p>
          </div>
          ${canAdmin ? '' : '<span class="text-[11px] text-slate-400">Admin/Owner only</span>'}
        </div>
        <form onsubmit="handleSaveAiSettings(event)" class="grid grid-cols-1 sm:grid-cols-5 gap-3 items-end text-xs">
          <label class="flex items-center space-x-2 p-2.5 rounded-xl bg-slate-50 border border-slate-200">
            <input type="checkbox" id="aiCfgEnabled" ${cfg.ai_enabled ? 'checked' : ''} ${canAdmin ? '' : 'disabled'}>
            <span class="font-semibold text-slate-700">AI Enabled</span>
          </label>
          <label class="flex items-center space-x-2 p-2.5 rounded-xl bg-slate-50 border border-slate-200">
            <input type="checkbox" id="aiCfgRedact" ${cfg.redact_pii_before_llm ? 'checked' : ''} ${canAdmin ? '' : 'disabled'}>
            <span class="font-semibold text-slate-700">Redact PII</span>
          </label>
          <div>
            <label class="block text-[11px] font-semibold text-slate-500 mb-1">Monthly Token Budget</label>
            <input type="number" id="aiCfgTokenBudget" value="${cfg.monthly_token_budget ?? ''}" placeholder="Unlimited" ${canAdmin ? '' : 'disabled'} class="w-full px-3 py-2 border border-slate-300 rounded-xl text-xs">
          </div>
          <div>
            <label class="block text-[11px] font-semibold text-slate-500 mb-1">Monthly Cost Cap ($)</label>
            <input type="number" step="0.01" id="aiCfgCostLimit" value="${cfg.monthly_cost_limit_usd ?? ''}" placeholder="Unlimited" ${canAdmin ? '' : 'disabled'} class="w-full px-3 py-2 border border-slate-300 rounded-xl text-xs">
          </div>
          <div>
            ${canAdmin ? '<button type="submit" class="w-full px-4 py-2 bg-brand-600 hover:bg-brand-700 text-white font-semibold rounded-xl text-xs">Save AI Policy</button>' : ''}
          </div>
        </form>
      </div>`;
  } catch (err) {
    root.innerHTML = `<div class="bg-rose-50 border border-rose-200 text-rose-700 p-4 rounded-xl text-xs">${escapeHtml(err.message)}</div>`;
  }
}

async function triggerHealthRecompute() {
  try {
    const res = await apiRequest('/api/crm/ai/health-scores/recompute/', 'POST', {});
    showToast(`Recomputed ${res.recomputed ?? 1} health score(s).`, 'success');
    await renderAiDashboardSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function handleAiMemorySearch(e) {
  e.preventDefault();
  const q = document.getElementById('aiMemSearchInput').value.trim();
  const box = document.getElementById('aiMemSearchResults');
  if (!q || !box) return;
  box.innerHTML = '<p class="text-xs text-slate-400">Searching vector memory...</p>';
  try {
    const res = await apiRequest('/api/crm/ai/memory/search/', 'POST', { query: q, top_k: 5 });
    const items = res.results || [];
    if (items.length === 0) {
      box.innerHTML = '<p class="text-xs text-slate-400">No memories matched your query yet.</p>';
      return;
    }
    box.innerHTML = items.map((m) => `
      <div class="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
        <div class="flex justify-between text-[10px] text-slate-400 mb-0.5">
          <span class="font-bold uppercase text-brand-700">${escapeHtml(m.source_type)} · ${escapeHtml(m.entity_type)} #${m.entity_id}</span>
          <span>Sim ${m.similarity_score}</span>
        </div>
        <p class="font-semibold text-slate-800">${escapeHtml(m.title)}</p>
        <p class="text-slate-600 text-[11px]">${escapeHtml(m.summary)}</p>
      </div>`).join('');
  } catch (err) {
    box.innerHTML = `<p class="text-xs text-rose-500">${escapeHtml(err.message)}</p>`;
  }
}

async function handleSaveAiSettings(e) {
  e.preventDefault();
  const budgetVal = document.getElementById('aiCfgTokenBudget').value.trim();
  const costVal = document.getElementById('aiCfgCostLimit')?.value.trim() || '';
  try {
    await apiRequest('/api/crm/ai/settings/', 'PATCH', {
      ai_enabled: document.getElementById('aiCfgEnabled').checked,
      redact_pii_before_llm: document.getElementById('aiCfgRedact').checked,
      monthly_token_budget: budgetVal ? Number(budgetVal) : null,
      monthly_cost_limit_usd: costVal ? costVal : null,
    });
    showToast('AI governance settings updated.', 'success');
    await renderAiDashboardSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function renderAiAgentSection() {
  const root = document.getElementById('aiAgentRoot');
  if (!root) return;
  root.innerHTML = '<p class="text-xs text-slate-400">Loading AI Sales Agent...</p>';
  try {
    const [recsRes, propsRes] = await Promise.all([
      apiRequest('/api/crm/ai/agent/recommendations/'),
      apiRequest('/api/crm/ai/agent/proposals/'),
    ]);
    const recs = recsRes.results || recsRes || [];
    const props = propsRes.results || propsRes || [];
    const canWrite = !isViewer();

    root.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 class="text-2xl font-extrabold text-slate-900">AI Sales Agent &amp; Approval Queue</h1>
          <p class="text-xs text-slate-500">AI lead prioritization, follow-up drafts, and human-in-the-loop CRM action approvals.</p>
        </div>
        ${canWrite ? `<button type="button" onclick="runLeadPrioritization()" class="px-4 py-2 bg-brand-600 hover:bg-brand-700 text-white text-xs font-semibold rounded-xl shadow-sm">
          <i class="fa-solid fa-bolt mr-1.5"></i>Prioritize Leads
        </button>` : ''}
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
          <h3 class="text-sm font-bold text-slate-900">Prioritized Leads &amp; Next Best Actions (${recs.length})</h3>
          ${recs.length === 0
            ? '<p class="text-xs text-slate-400 py-4">Run "Prioritize Leads" to score open leads and generate follow-up recommendations.</p>'
            : `<div class="space-y-2.5">${recs.slice(0, 10).map((r) => `
              <div class="p-3 rounded-xl border border-slate-200 bg-slate-50/70 space-y-1">
                <div class="flex items-center justify-between">
                  <span class="font-bold text-xs text-slate-900">${escapeHtml(r.lead_name)} <span class="text-slate-400 font-normal">· ${escapeHtml(r.lead_company || '')}</span></span>
                  <span class="px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${r.priority_tier === 'hot' ? 'bg-rose-100 text-rose-700' : 'bg-indigo-100 text-brand-700'}">${escapeHtml(r.priority_tier)} · ${r.ai_priority_score}</span>
                </div>
                <p class="text-xs text-brand-700 font-semibold">${escapeHtml(r.next_best_action)}</p>
                <p class="text-[11px] text-slate-500">${escapeHtml(r.rationale)}</p>
              </div>`).join('')}</div>`}
        </div>

        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
          <h3 class="text-sm font-bold text-slate-900">Action Proposals Queue (${props.length})</h3>
          ${props.length === 0
            ? '<p class="text-xs text-slate-400 py-4">No agent action proposals queued yet.</p>'
            : `<div class="space-y-2.5">${props.slice(0, 12).map((p) => `
              <div class="p-3 rounded-xl border border-slate-200 bg-white space-y-2">
                <div class="flex items-center justify-between gap-2">
                  <span class="text-xs font-bold text-slate-900">${escapeHtml(p.title)}</span>
                  <span class="px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${p.status === 'pending' ? 'bg-amber-100 text-amber-700' : (p.status === 'executed' ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-600')}">${escapeHtml(p.status)}</span>
                </div>
                <p class="text-[11px] text-slate-500">${escapeHtml(p.rationale)}</p>
                ${p.status === 'pending' && canWrite ? `
                  <div class="flex gap-2 pt-1">
                    <button type="button" onclick="approveAgentProposal(${p.id})" class="px-3 py-1 bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-semibold rounded-lg">Approve &amp; Execute</button>
                    <button type="button" onclick="rejectAgentProposal(${p.id})" class="px-3 py-1 bg-slate-100 hover:bg-slate-200 text-slate-700 text-[11px] font-semibold rounded-lg">Reject</button>
                  </div>` : ''}
              </div>`).join('')}</div>`}
        </div>
      </div>`;
  } catch (err) {
    root.innerHTML = `<div class="bg-rose-50 border border-rose-200 text-rose-700 p-4 rounded-xl text-xs">${escapeHtml(err.message)}</div>`;
  }
}

async function runLeadPrioritization() {
  try {
    const res = await apiRequest('/api/crm/ai/agent/prioritize-leads/', 'POST', { limit: 25, create_proposals: true });
    showToast(`Prioritized ${res.prioritized} lead(s).`, 'success');
    await renderAiAgentSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function approveAgentProposal(id) {
  try {
    await apiRequest(`/api/crm/ai/agent/proposals/${id}/approve/`, 'POST', {});
    showToast('Proposal approved and executed.', 'success');
    await renderAiAgentSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function rejectAgentProposal(id) {
  try {
    await apiRequest(`/api/crm/ai/agent/proposals/${id}/reject/`, 'POST', { reason: 'Dismissed in UI' });
    showToast('Proposal rejected.', 'info');
    await renderAiAgentSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function renderAiMeetingsSection() {
  const root = document.getElementById('aiMeetingsRoot');
  if (!root) return;
  root.innerHTML = '<p class="text-xs text-slate-400">Loading Meeting Intelligence &amp; Deal Autopsy...</p>';
  try {
    const [meetRes, autRes] = await Promise.all([
      apiRequest('/api/crm/ai/meetings/analyze/'),
      apiRequest('/api/crm/ai/autopsies/insights/'),
    ]);
    const meetings = meetRes.results || meetRes || [];
    const summary = autRes.summary || {};
    const autopsies = autRes.recent_autopsies || [];
    const canWrite = !isViewer();

    root.innerHTML = `
      <div>
        <h1 class="text-2xl font-extrabold text-slate-900">Meeting Intelligence &amp; Deal Autopsy</h1>
        <p class="text-xs text-slate-500">Summarize transcripts, auto-extract follow-up tasks, and analyze won/lost deal patterns.</p>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-4">
          <h3 class="text-sm font-bold text-slate-900">Analyze Meeting Transcript</h3>
          ${canWrite ? `
          <form onsubmit="handleAnalyzeMeeting(event)" class="space-y-3 text-xs">
            <input id="aiMeetTitle" required placeholder="Meeting title (e.g. Acme Security Review)" class="w-full px-3 py-2 border border-slate-300 rounded-xl">
            <textarea id="aiMeetTranscript" required rows="4" placeholder="Paste meeting notes or transcript lines..." class="w-full px-3 py-2 border border-slate-300 rounded-xl"></textarea>
            <label class="flex items-center gap-2 text-slate-600">
              <input type="checkbox" id="aiMeetAutoTasks" checked>
              <span>Auto-create CRM tasks from extracted action items</span>
            </label>
            <button type="submit" class="px-4 py-2 bg-brand-600 hover:bg-brand-700 text-white font-semibold rounded-xl">Analyze Transcript</button>
          </form>` : '<p class="text-xs text-slate-400">Viewers have read-only access.</p>'}
          <div class="space-y-2.5 pt-2 border-t border-slate-100">
            <h4 class="text-xs font-bold uppercase text-slate-400">Recent Analyzed Meetings (${meetings.length})</h4>
            ${meetings.slice(0, 6).map((m) => `
              <div class="p-3 rounded-xl bg-slate-50 border border-slate-200 space-y-1">
                <div class="flex justify-between">
                  <span class="text-xs font-bold text-slate-900">${escapeHtml(m.title)}</span>
                  <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-white border border-slate-200">${escapeHtml(m.sentiment)}</span>
                </div>
                <p class="text-[11px] text-slate-600">${escapeHtml(m.executive_summary)}</p>
                <div class="flex items-center justify-between pt-1">
                  <p class="text-[10px] text-slate-400">${(m.action_items || []).length} action item(s) · ${(m.created_task_ids || []).length} task(s) created</p>
                  ${canWrite && !(m.created_task_ids || []).length && (m.action_items || []).length ? `<button type="button" onclick="createTasksFromMeetingUi(${m.id})" class="px-2.5 py-0.5 bg-brand-600 text-white rounded text-[10px] font-semibold">Create Tasks</button>` : ''}
                </div>
              </div>`).join('') || '<p class="text-xs text-slate-400">No meetings analyzed yet.</p>'}
          </div>
        </div>

        <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-4">
          <h3 class="text-sm font-bold text-slate-900">Win / Loss Deal Autopsy Insights</h3>
          <div class="grid grid-cols-3 gap-3 text-center">
            <div class="p-3 rounded-xl bg-slate-50 border border-slate-200"><p class="text-[10px] uppercase text-slate-400 font-bold">Total</p><p class="text-lg font-extrabold">${summary.total_autopsies ?? 0}</p></div>
            <div class="p-3 rounded-xl bg-emerald-50 border border-emerald-200"><p class="text-[10px] uppercase text-emerald-700 font-bold">Won</p><p class="text-lg font-extrabold text-emerald-700">${summary.won_analyzed ?? 0}</p></div>
            <div class="p-3 rounded-xl bg-rose-50 border border-rose-200"><p class="text-[10px] uppercase text-rose-700 font-bold">Lost</p><p class="text-lg font-extrabold text-rose-700">${summary.lost_analyzed ?? 0}</p></div>
          </div>
          <div class="space-y-2">
            ${autopsies.slice(0, 6).map((a) => `
              <div class="p-3 rounded-xl border border-slate-200 space-y-1">
                <div class="flex justify-between">
                  <span class="text-xs font-bold text-slate-900">${escapeHtml(a.deal_title)}</span>
                  <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded ${a.outcome === 'won' ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'}">${escapeHtml(a.outcome)}</span>
                </div>
                <p class="text-xs font-semibold text-slate-700">${escapeHtml(a.primary_cause)}</p>
                <p class="text-[11px] text-slate-500">${escapeHtml(a.lessons_learned)}</p>
              </div>`).join('') || '<p class="text-xs text-slate-400">Open any Closed Won or Closed Lost deal drawer to generate its Deal Autopsy.</p>'}
          </div>
        </div>
      </div>`;
  } catch (err) {
    root.innerHTML = `<div class="bg-rose-50 border border-rose-200 text-rose-700 p-4 rounded-xl text-xs">${escapeHtml(err.message)}</div>`;
  }
}

async function createTasksFromMeetingUi(meetingId) {
  try {
    const res = await apiRequest(`/api/crm/ai/meetings/${meetingId}/create-tasks/`, 'POST', {});
    showToast(`Created ${(res.created_task_ids || []).length} CRM task(s).`, 'success');
    await renderAiMeetingsSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function handleAnalyzeMeeting(e) {
  e.preventDefault();
  try {
    await apiRequest('/api/crm/ai/meetings/analyze/', 'POST', {
      title: document.getElementById('aiMeetTitle').value.trim(),
      transcript: document.getElementById('aiMeetTranscript').value.trim(),
      auto_create_tasks: document.getElementById('aiMeetAutoTasks').checked,
    });
    showToast('Meeting analyzed successfully.', 'success');
    await renderAiMeetingsSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function renderAiWorkflowsSection() {
  const root = document.getElementById('aiWorkflowsRoot');
  if (!root) return;
  root.innerHTML = '<p class="text-xs text-slate-400">Loading Natural Language Workflow Builder...</p>';
  try {
    const res = await apiRequest('/api/crm/ai/workflows/');
    const rules = res.results || res || [];
    const canWrite = !isViewer();

    root.innerHTML = `
      <div>
        <h1 class="text-2xl font-extrabold text-slate-900">Natural Language Workflow Builder</h1>
        <p class="text-xs text-slate-500">Describe CRM automation rules in plain English; compiled into allowlisted, approval-safe workflows.</p>
      </div>

      ${canWrite ? `
      <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
        <h3 class="text-sm font-bold text-slate-900">Compile New Automation Rule</h3>
        <form onsubmit="handleCompileWorkflow(event)" class="flex flex-col sm:flex-row gap-2">
          <input id="aiWfInstruction" required placeholder="e.g. When a hot lead with score >= 80 is created, create a follow-up task and notify team" class="flex-1 px-3 py-2 border border-slate-300 rounded-xl text-xs">
          <button type="submit" class="px-4 py-2 bg-brand-600 hover:bg-brand-700 text-white text-xs font-semibold rounded-xl shrink-0">Compile &amp; Save</button>
        </form>
      </div>` : ''}

      <div class="bg-white p-5 rounded-2xl border border-slate-200 shadow-2xs space-y-3">
        <h3 class="text-sm font-bold text-slate-900">Configured Workflow Rules (${rules.length})</h3>
        ${rules.length === 0
          ? '<p class="text-xs text-slate-400 py-4">No AI workflows compiled yet.</p>'
          : `<div class="space-y-2.5">${rules.map((w) => `
            <div class="p-3.5 rounded-xl border border-slate-200 bg-slate-50/70 space-y-1.5">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="text-xs font-bold text-slate-900">${escapeHtml(w.name)}</span>
                <div class="flex items-center gap-1.5">
                  <span class="px-2 py-0.5 rounded bg-indigo-50 text-brand-700 text-[10px] font-bold">${escapeHtml(w.trigger_event)}</span>
                  <span class="px-2 py-0.5 rounded ${w.is_active ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-200 text-slate-600'} text-[10px] font-bold">${w.is_active ? 'Active' : 'Draft'}</span>
                  ${canWrite ? `<button type="button" onclick="toggleWorkflowActive(${w.id}, ${!w.is_active})" class="px-2 py-0.5 bg-white border border-slate-300 text-slate-700 rounded text-[10px] font-semibold">${w.is_active ? 'Pause' : 'Activate'}</button>` : ''}
                  ${canWrite ? `<button type="button" onclick="runWorkflowRuleTest(${w.id})" class="px-2.5 py-0.5 bg-slate-900 text-white rounded text-[10px] font-semibold">Test Run</button>` : ''}
                </div>
              </div>
              <p class="text-[11px] text-slate-500">${escapeHtml(w.description || w.natural_language_prompt)}</p>
              <p class="text-[10px] text-slate-400">Runs: ${w.run_count} · Approval required: ${w.requires_approval ? 'Yes' : 'No'}</p>
            </div>`).join('')}</div>`}
      </div>`;
  } catch (err) {
    root.innerHTML = `<div class="bg-rose-50 border border-rose-200 text-rose-700 p-4 rounded-xl text-xs">${escapeHtml(err.message)}</div>`;
  }
}

async function handleCompileWorkflow(e) {
  e.preventDefault();
  const instruction = document.getElementById('aiWfInstruction').value.trim();
  try {
    await apiRequest('/api/crm/ai/workflows/compile/', 'POST', {
      instruction,
      save: true,
      is_active: true,
    });
    showToast('Workflow compiled and saved.', 'success');
    await renderAiWorkflowsSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function toggleWorkflowActive(id, nextState) {
  try {
    await apiRequest(`/api/crm/ai/workflows/${id}/`, 'PATCH', { is_active: nextState });
    showToast(`Workflow ${nextState ? 'activated' : 'paused'}.`, 'success');
    await renderAiWorkflowsSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function runWorkflowRuleTest(id) {
  try {
    const res = await apiRequest(`/api/crm/ai/workflows/${id}/run/`, 'POST', { payload: { score: 85, amount: 25000 } });
    showToast(`Workflow run status: ${res.status}`, 'info');
    await renderAiWorkflowsSection();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function loadEntityDrawerAiPanel(entityType, entityId) {
  const box = document.getElementById('drawerAiPanel');
  if (!box) return;
  const canWrite = !isViewer();
  box.innerHTML = `
    <div class="p-3.5 rounded-xl bg-indigo-50/60 border border-indigo-100 space-y-2.5">
      <div class="flex items-center justify-between">
        <span class="text-xs font-bold text-brand-700 flex items-center gap-1.5">
          <i class="fa-solid fa-wand-magic-sparkles"></i>AI Intelligence
        </span>
        <div class="flex gap-1.5">
          ${canWrite && ['company', 'contact', 'deal'].includes(entityType)
            ? `<button type="button" onclick="drawerRecomputeHealth('${entityType}', ${entityId})" class="px-2 py-1 bg-white border border-indigo-200 text-brand-700 rounded-lg text-[10px] font-semibold">Health</button>`
            : ''}
          ${canWrite && ['lead', 'contact', 'deal'].includes(entityType)
            ? `<button type="button" onclick="drawerDraftFollowup('${entityType}', ${entityId})" class="px-2 py-1 bg-white border border-indigo-200 text-brand-700 rounded-lg text-[10px] font-semibold">Draft Follow-Up</button>`
            : ''}
          ${canWrite && entityType === 'deal'
            ? `<button type="button" onclick="drawerGenerateAutopsy(${entityId})" class="px-2 py-1 bg-white border border-indigo-200 text-brand-700 rounded-lg text-[10px] font-semibold">Autopsy</button>`
            : ''}
        </div>
      </div>
      <div id="drawerAiResult" class="text-[11px] text-slate-600">Loading cached memory &amp; health context...</div>
    </div>`;
  try {
    const [ctx, hsRes] = await Promise.all([
      apiRequest(`/api/crm/ai/memory/context/?entity_type=${entityType}&entity_id=${entityId}`).catch(() => null),
      ['company', 'contact', 'deal'].includes(entityType)
        ? apiRequest(`/api/crm/ai/health-scores/?entity_type=${entityType}`).catch(() => null)
        : Promise.resolve(null),
    ]);
    const out = document.getElementById('drawerAiResult');
    if (!out) return;
    const hsList = hsRes ? (hsRes.results || hsRes || []) : [];
    const hs = hsList.find((item) => Number(item.entity_id) === Number(entityId));
    const parts = [];
    if (hs) parts.push(`<div>${riskBadgeHtml(hs.risk_level)} <strong class="ml-1">${hs.score}/100</strong> — ${escapeHtml(hs.ai_summary)}</div>`);
    if (ctx) parts.push(`<div class="text-[10px] text-slate-500">Customer Memory: <strong>${ctx.total_memories || 0}</strong> indexed chunk(s).</div>`);
    out.innerHTML = parts.length ? parts.join('') : 'Select an AI action above for contextual insights.';
  } catch (_) {}
}

async function drawerRecomputeHealth(entityType, entityId) {
  const out = document.getElementById('drawerAiResult');
  try {
    const h = await apiRequest('/api/crm/ai/health-scores/recompute/', 'POST', { entity_type: entityType, entity_id: entityId });
    if (out) out.innerHTML = `<div class="space-y-1"><div>${riskBadgeHtml(h.risk_level)} <strong class="ml-1">${h.score}/100</strong></div><p>${escapeHtml(h.ai_summary)}</p></div>`;
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function drawerDraftFollowup(entityType, entityId) {
  const out = document.getElementById('drawerAiResult');
  try {
    const res = await apiRequest('/api/crm/ai/agent/draft-followup/', 'POST', { entity_type: entityType, entity_id: entityId, channel: 'email' });
    if (out) out.innerHTML = `<div class="space-y-1"><p class="font-bold text-slate-800">${escapeHtml(res.draft.subject)}</p><p class="whitespace-pre-wrap">${escapeHtml(res.draft.body)}</p></div>`;
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function drawerGenerateAutopsy(dealId) {
  const out = document.getElementById('drawerAiResult');
  try {
    const a = await apiRequest(`/api/crm/ai/deals/${dealId}/autopsy/`, 'POST', {});
    if (out) out.innerHTML = `<div class="space-y-1"><p class="font-bold text-slate-800">${escapeHtml(a.outcome.toUpperCase())}: ${escapeHtml(a.primary_cause)}</p><p>${escapeHtml(a.lessons_learned)}</p></div>`;
  } catch (err) {
    showToast(err.message, 'error');
  }
}

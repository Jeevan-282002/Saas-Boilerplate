/* SaaSForge CRM — Conversational CRM Copilot Widget */

const CRMChatUI = {
  isOpen: false,
  sending: false,
  historyLoaded: false,
  messages: [],
};

function formatChatTime(isoString) {
  try {
    const dt = isoString ? new Date(isoString) : new Date();
    if (Number.isNaN(dt.getTime())) return '';
    return dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch (_) {
    return '';
  }
}

function toggleCrmChat(forceState = null) {
  const panel = document.getElementById('crmChatPanel');
  const btn = document.getElementById('crmChatToggleBtn');
  if (!panel || !btn) return;
  CRMChatUI.isOpen = forceState !== null ? forceState : !CRMChatUI.isOpen;
  panel.classList.toggle('hidden', !CRMChatUI.isOpen);
  const sub = document.getElementById('crmChatOrgSubtitle');
  if (sub && typeof CRMState !== 'undefined' && CRMState.orgName) {
    sub.textContent = `Connected · ${CRMState.orgName}`;
  }
  if (CRMChatUI.isOpen) {
    if (!CRMChatUI.historyLoaded) loadCrmChatHistory();
    setTimeout(() => document.getElementById('crmChatInput')?.focus(), 80);
  }
}

function formatBotText(raw) {
  const safe = escapeHtml(raw || '');
  return safe
    .replace(
      /^### (.+)$/gm,
      '<div class="font-bold text-slate-900 text-[13px] pb-1 mb-1 border-b border-slate-100">$1</div>',
    )
    .replace(/\*\*(.+?)\*\*/g, '<strong class="font-semibold text-slate-900">$1</strong>')
    .replace(/\*(.+?)\*/g, '<em class="italic text-slate-700">$1</em>')
    .replace(
      /`([^`]+)`/g,
      '<code class="px-1.5 py-0.5 bg-slate-100 rounded text-[11px] font-mono text-brand-700">$1</code>',
    )
    .replace(
      /^- (.+)$/gm,
      '<div class="pl-2 flex items-start space-x-1.5 my-0.5"><span class="text-brand-600 font-bold">&bull;</span><span>$1</span></div>',
    )
    .replace(/\n/g, '<br>');
}

function renderChatMessages() {
  const feed = document.getElementById('crmChatMessages');
  if (!feed) return;

  if (CRMChatUI.messages.length === 0 && !CRMChatUI.sending) {
    const orgLabel =
      typeof CRMState !== 'undefined' && CRMState.orgName ? escapeHtml(CRMState.orgName) : 'your CRM';
    feed.innerHTML = `
      <div class="bg-white border border-slate-200 rounded-2xl p-4 text-xs text-slate-700 space-y-3 shadow-2xs">
        <div class="flex items-center space-x-2.5">
          <div class="w-8 h-8 rounded-xl bg-brand-600 text-white flex items-center justify-center shrink-0">
            <i class="fa-solid fa-sparkles text-xs"></i>
          </div>
          <div>
            <p class="font-bold text-slate-900">SaaSForge CRM Copilot</p>
            <p class="text-[11px] text-slate-500">Live workspace: ${orgLabel}</p>
          </div>
        </div>
        <p class="text-slate-600 leading-relaxed">Ask me to inspect any contact or company, summarize your sales pipeline, check priorities, add notes, convert leads, or move deals.</p>
        <div class="grid grid-cols-1 gap-1.5 pt-1">
          <button type="button" onclick="sendChatPrompt('Show me CRM summary')"
            class="text-left px-3 py-2 rounded-xl bg-slate-50 hover:bg-indigo-50 border border-slate-200 hover:border-indigo-200 text-[11px] font-medium text-slate-700 transition">
            <i class="fa-solid fa-chart-line text-brand-600 mr-1.5"></i>Show me CRM summary
          </button>
          <button type="button" onclick="sendChatPrompt('What should I do next?')"
            class="text-left px-3 py-2 rounded-xl bg-slate-50 hover:bg-indigo-50 border border-slate-200 hover:border-indigo-200 text-[11px] font-medium text-slate-700 transition">
            <i class="fa-solid fa-bolt text-amber-500 mr-1.5"></i>What should I do next?
          </button>
          <button type="button" onclick="sendChatPrompt('List contacts')"
            class="text-left px-3 py-2 rounded-xl bg-slate-50 hover:bg-indigo-50 border border-slate-200 hover:border-indigo-200 text-[11px] font-medium text-slate-700 transition">
            <i class="fa-solid fa-address-book text-emerald-600 mr-1.5"></i>List contacts &amp; accounts
          </button>
        </div>
      </div>`;
    return;
  }

  feed.innerHTML = CRMChatUI.messages.map((m) => {
    const timeLabel = formatChatTime(m.created_at);
    if (m.role === 'user') {
      return `
        <div class="flex flex-col items-end space-y-0.5">
          <div class="max-w-[85%] bg-brand-600 text-white px-3.5 py-2.5 rounded-2xl rounded-br-xs text-xs shadow-2xs break-words leading-relaxed">
            ${escapeHtml(m.content)}
          </div>
          ${timeLabel ? `<span class="text-[10px] text-slate-400 pr-1">${timeLabel}</span>` : ''}
        </div>`;
    }

    const cardsHtml = (m.cards || []).length > 0
      ? `<div class="mt-2.5 pt-2 border-t border-slate-100 space-y-1.5">${m.cards.map((c) => {
          const clickAction = c.kind === 'entity'
            ? `switchSection('${escapeHtml(c.section)}'); openEntityDrawer('${escapeHtml(c.entity_type)}', ${Number(c.entity_id)})`
            : `switchSection('${escapeHtml(c.section || 'dashboard')}')`;
          return `
            <button type="button" onclick="${clickAction}"
              class="w-full text-left bg-slate-50 hover:bg-indigo-50 border border-slate-200 hover:border-indigo-200 rounded-xl px-2.5 py-2 flex items-center justify-between gap-2 transition">
              <div class="min-w-0">
                <p class="text-xs font-bold text-slate-900 truncate">${escapeHtml(c.title)}</p>
                <p class="text-[11px] text-slate-500 truncate">${escapeHtml(c.subtitle || '')}</p>
              </div>
              <span class="text-[10px] font-bold uppercase px-2 py-0.5 rounded bg-white border border-slate-200 text-brand-700 shrink-0">${escapeHtml(c.badge || 'Open')}</span>
            </button>`;
        }).join('')}</div>`
      : '';

    return `
      <div class="flex items-start space-x-2">
        <div class="w-6 h-6 rounded-lg bg-slate-900 text-white flex items-center justify-center shrink-0 mt-0.5">
          <i class="fa-solid fa-robot text-[10px]"></i>
        </div>
        <div class="flex-1 min-w-0 flex flex-col items-start space-y-0.5">
          <div class="max-w-full bg-white border border-slate-200 px-3.5 py-2.5 rounded-2xl rounded-tl-xs text-xs text-slate-700 shadow-2xs">
            <div class="leading-relaxed">${formatBotText(m.content)}</div>
            ${cardsHtml}
          </div>
          ${timeLabel ? `<span class="text-[10px] text-slate-400 pl-1">${timeLabel}</span>` : ''}
        </div>
      </div>`;
  }).join('');

  if (CRMChatUI.sending) {
    feed.innerHTML += `
      <div class="flex items-start space-x-2">
        <div class="w-6 h-6 rounded-lg bg-slate-900 text-white flex items-center justify-center shrink-0 mt-0.5">
          <i class="fa-solid fa-robot text-[10px]"></i>
        </div>
        <div class="bg-white border border-slate-200 px-3.5 py-2.5 rounded-2xl rounded-tl-xs text-xs text-slate-500 flex items-center space-x-1.5 shadow-2xs">
          <span class="w-1.5 h-1.5 rounded-full bg-brand-600 animate-bounce"></span>
          <span class="w-1.5 h-1.5 rounded-full bg-brand-600 animate-bounce" style="animation-delay:0.15s"></span>
          <span class="w-1.5 h-1.5 rounded-full bg-brand-600 animate-bounce" style="animation-delay:0.3s"></span>
          <span class="text-[11px] text-slate-400 ml-1">Thinking...</span>
        </div>
      </div>`;
  }
  feed.scrollTop = feed.scrollHeight;
}

function renderChatSuggestions(list) {
  const wrap = document.getElementById('crmChatSuggestions');
  if (!wrap) return;
  const items = (list && list.length) ? list : [
    'Show me CRM summary',
    'What should I do next?',
    'List hot leads',
    'List contacts',
  ];
  wrap.innerHTML = items.map((prompt) => `
    <button type="button" onclick="sendChatPrompt('${escapeHtml(prompt)}')"
      class="text-[11px] font-medium px-2.5 py-1 rounded-full bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-brand-700 border border-slate-200 shrink-0 transition">
      ${escapeHtml(prompt)}
    </button>`).join('');
}

async function loadCrmChatHistory() {
  if (!CRMState.authToken || !CRMState.orgSlug) return;
  try {
    const data = await apiRequest('/api/crm/chat/history/');
    CRMChatUI.messages = data.messages || [];
    CRMChatUI.historyLoaded = true;
    renderChatMessages();
    renderChatSuggestions(data.suggestions);
  } catch (_) {
    // non-fatal
  }
}

async function clearCrmChatHistory() {
  try {
    await apiRequest('/api/crm/chat/history/', 'DELETE');
    CRMChatUI.messages = [];
    renderChatMessages();
    renderChatSuggestions();
    showToast('Chat history cleared.', 'info');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

function sendChatPrompt(text) {
  const input = document.getElementById('crmChatInput');
  if (!input) return;
  input.value = text;
  handleSendCrmChat(new Event('submit'));
}

async function handleSendCrmChat(e) {
  e.preventDefault();
  if (CRMChatUI.sending) return;
  const input = document.getElementById('crmChatInput');
  const msg = (input?.value || '').trim();
  if (!msg) return;

  input.value = '';
  CRMChatUI.sending = true;
  CRMChatUI.messages.push({ role: 'user', content: msg, created_at: new Date().toISOString() });
  renderChatMessages();

  try {
    const res = await apiRequest('/api/crm/chat/', 'POST', { message: msg });
    CRMChatUI.messages.push({
      role: 'assistant',
      content: res.reply,
      intent: res.intent,
      cards: res.cards || [],
      mutated: Boolean(res.mutated),
      created_at: res.assistant_message?.created_at || new Date().toISOString(),
    });
    renderChatSuggestions(res.suggestions);
    if (res.mutated && typeof switchSection === 'function') {
      await Promise.all([
        populateCompanyDropdowns(),
        switchSection(CRMState.activeSection || 'dashboard'),
      ]);
    }
  } catch (err) {
    CRMChatUI.messages.push({
      role: 'assistant',
      content: `Sorry, I couldn't complete that request: ${err.message}`,
      cards: [],
      created_at: new Date().toISOString(),
    });
  } finally {
    CRMChatUI.sending = false;
    renderChatMessages();
    input.focus();
  }
}

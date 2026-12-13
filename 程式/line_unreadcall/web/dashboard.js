// Copyright (C) 2026 黃郁翔
// SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
'use strict';
const $ = (id) => document.getElementById(id);
const fragment = new URLSearchParams(location.hash.slice(1)).get('session');
if (fragment) {
  sessionStorage.setItem('line_unreadcall_session', fragment);
  history.replaceState(null, '', location.pathname);
}
let token = sessionStorage.getItem('line_unreadcall_session') || '';
let selected = null, offset = 0, requestNumber = 0, lastList = '', delay;
const size = 30;
const decisionNames = {call:'建議來電', skip:'無須來電', manual:'人工確認'};
const triggerNames = {keyword:'關鍵字命中', sender:'人別命中', member:'人別命中', group:'群組命中', ai_approved:'AI 審核是'};
const outcomes = {
  ai_collecting:['AI 收集中','working'], ai_reviewing:['AI 審核中','working'],
  ai_declined:['AI 審核否'], ai_error:['AI 審核失敗','problem'], ai_cancelled:['AI 審核已取消'],
  key_locked:['金鑰未解鎖','problem'], budget_exceeded:['AI 預算不足','problem'],
  ai_busy:['AI 忙碌，未送審','problem'], batch_expired:['送審逾時','problem'],
  dialing:['撥打中','working'], answered:['已撥打 · 已接通','success'], no_answer:['已撥打 · 未接聽','call'],
  rejected:['通話遭拒','problem'], failed:['撥號失敗','problem'], cancelled:['撥號已取消'],
  handed_off:['已交給 Linphone'], cooldown:['冷靜期 · 已略過','call'], call_busy:['已有通話 · 已略過','call'],
  off:['提醒已關閉'], rule_off:['規則不撥打'], ai_off:['AI 未啟用'], no_match:['未命中'],
  expired:['超過提醒時限'], interrupted:['處理中斷','problem'],
};
function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function alertUser(message) {
  $('error').textContent = message;
  $('error').hidden = !message;
}
async function api(path, method='GET', data) {
  const headers = {Authorization:'Bearer ' + token};
  if (data !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch('api/v1/' + path, {method,headers,body:JSON.stringify(data),cache:'no-store'});
  if (res.status === 401) {
    $('login').hidden = false;
    $('state').hidden = true;
    $('state').value = '';
    throw new Error('請使用本機金鑰登入，或從專案的啟動檔開啟收件匣。');
  }
  const result = await res.json();
  if (!res.ok) throw new Error(result.error || '本機 API 暫時無法使用');
  return result;
}
function stamp(t, short=false) {
  const time = new Date(t);
  if (!t || Number.isNaN(time.valueOf())) return '時間未提供';
  return new Intl.DateTimeFormat('zh-TW', {year:short?undefined:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',hour12:false}).format(time);
}
function tag(event) {return node('span', event.app_name, 'tag' + (event.app_name==='LINE'?' line':''));}
function statusBadges(event, compact=false) {
  const group = node('span',null,'statuses');
  const trigger = triggerNames[event.reminder_trigger];
  const legacy = decisionNames[event.decision];
  const fallback = event.app_name === 'LINE' && 'reminder_state' in event ? '無判讀紀錄' : '僅收錄';
  const [label,tone] = outcomes[event.reminder_state] || [legacy || fallback];
  if (trigger && !compact) group.append(node('span',trigger,'status match'));
  group.append(node('span',label,tone ? 'status '+tone : 'status'));
  if (compact && trigger) group.title = trigger + ' · ' + label;
  return group;
}
function reminderNote(event) {
  const notes = [];
  if (event.reminder_trigger === 'member') notes.push('符合群組內指定傳訊者的規則。');
  if (event.reminder_trigger === 'ai_approved' || event.reminder_state === 'ai_declined')
    notes.push('AI 判讀整批通知，同一批共用判讀結果。');
  const note = ({
    ai_collecting:'正在收集同一批通知，尚未送審。', ai_declined:'這批通知不需撥打。',
    dialing:'Linphone 正在撥號或通話，結束後會顯示結果。',
    no_answer:'Linphone 回報曾響鈴，未接聽。', rejected:'通話協商遭拒（SIP 488），請確認手機的 SRTP 設定。',
    cooldown:event.reminder_trigger ? '請求撥號時仍在冷靜期，不會補撥。' : '收到時在冷靜期，未送審、不補撥。',
    call_busy:'上一通電話尚未結束，這則沒有另撥。', interrupted:'程式結束前沒有收到最終結果。',
    key_locked:'未解鎖 OpenAI 金鑰，這批通知未送審。', handed_off:'請在 Linphone 通話紀錄確認結果。',
  })[event.reminder_state];
  if (note) notes.push(note);
  return notes.join('');
}
function drawDetail(event) {
  const wrap = $('detail');
  wrap.replaceChildren();
  if (!event) {wrap.append(node('p','選擇一則通知以查看內容。','empty')); return;}
  const head = node('div',null,'metaLine'); head.append(tag(event),statusBadges(event));
  wrap.append(head,node('h2',event.sender || event.title || '通知詳情'));
  const dl = node('dl',null,'metadata');
  const titleOnly = !event.sender && !event.conversation && Boolean(event.title?.trim());
  const contact = titleOnly ? ['通知顯示名稱', event.title] : ['來訊者', event.sender || '通知未明確指出'];
  const pairs = [['通知時間',stamp(event.time)],['通知來源',({iphone_mirror:'iPhone 轉送', mac_notification_center:'Mac 通知中心', windows_notification_center:'Windows 通知中心', read_only_feed:'唯讀訊息來源'})[event.source]],contact,
    ['辨識依據',event.sender_source],['對話或群組',event.conversation],['原始標題',titleOnly ? null : event.title],
    ['副標題',event.subtitle],['App 識別碼',event.app_id],['提醒說明',reminderNote(event)]];
  pairs.forEach(([name,val])=>{if(val)dl.append(node('dt',name),node('dd',val));});
  wrap.append(dl,node('h3','通知內容'),node('p',event.body || '這則通知未提供文字預覽。','bodyText'));
  if(event.reason) {
    const box=node('div',null,'reason');box.append(node('h3','審核理由'),node('p',event.reason,'bodyText'));
    wrap.append(box);
  }
}
function drawList(events) {
  const active=events.find(e=>e.notification_id===selected) || events[0];
  selected=active?active.notification_id:null;
  const signature=JSON.stringify([events,selected]);
  if(signature===lastList)return;
  lastList=signature;
  const list=$('list');list.replaceChildren();
  if(!events.length) list.append(node('p',$('app').value==='LINE'?'目前沒有符合條件的 LINE 通知。':'目前沒有符合條件的通知。','empty'));
  for(const event of events) {
    const row=node('button',null,'item'+(event===active?' active':''));
    row.setAttribute('aria-pressed',String(event===active));
    const top=node('div',null,'metaLine');top.append(tag(event),statusBadges(event,true),node('time',stamp(event.time,true)));
    const name = event.sender && event.conversation ? event.sender + ' · ' + event.conversation
      : event.sender || event.title || '未提供顯示名稱';
    row.append(top,node('b',name),node('span',event.body || '無文字預覽','snippet'));
    row.onclick=()=>{selected=event.notification_id;drawList(events);};
    list.append(row);
  }
  drawDetail(active);
}
async function refresh() {
  if (!token) { $('login').hidden=false; return; }
  const seq=++requestNumber;
  const qs=new URLSearchParams({limit:String(size),offset:String(offset),app:$('app').value,reminder:$('state').hidden?'':$('state').value,search:$('search').value});
  try {
    const [s,items]=await Promise.all([api('status'),api('notifications?'+qs)]);
    if(seq!==requestNumber)return;
    $('login').hidden=true;
    for(const key of ['total','line','messages','ai_active','dialed']) $(key).textContent=s[key] ?? '—';
    $('ai_active').parentElement.hidden = $('dialed').parentElement.hidden = $('state').hidden = s.ai_active == null;
    if (s.ai_active == null) $('state').value = '';
    const cap=s.capture.status;
    $('capture').className=cap==='active'?'active':'';
    $('captureText').textContent=({active:'正在擷取',starting:'正在連線',external:'從擷取檔讀取',unavailable:'顯示已存通知'})[cap] || '連線中';
    $('capture').title=s.capture.detail || '';
    const mirrorHint={permission:'終端機未獲准讀取 iPhone 轉送來源。',unreadable:'iPhone 轉送檔暫時無法解析。',
      missing:'這台 Mac 尚未找到 iPhone 轉送索引。',line_unregistered:'iPhone 轉送索引裡尚未找到 LINE。',
      no_deliveries:'iPhone 已登記 LINE，目前沒有已送達通知檔。',no_previews:'iPhone LINE 檔中目前沒有可辨識的文字預覽。'};
    const windows = s.capture.source==='windows_notification_center';
    const waiting = windows && cap==='active' && (s.capture.detail || s.line===0);
    if (windows && cap==='active') $('captureText').textContent=waiting ? '等待 LINE 通知' : '正在擷取 Windows 通知';
    const hint = $('captureHint');
    hint.hidden = !(waiting || (windows && cap==='unavailable'));
    if (!hint.hidden) {
      const text = s.capture.detail || (waiting ? '尚未擷取到 LINE 通知。' : '無法讀取 Windows 通知中心。');
      if ($('captureHintText').textContent !== text) $('captureHintText').textContent = text;
    }
    const warning = !windows && cap==='unavailable' ? '通知來源暫時無法讀取。已儲存的通知仍可查閱。' : mirrorHint[s.capture.mirror];
    const historyWarning = s.owner && s.ai_active == null ? '請重新啟動收件匣，載入新版提醒狀態。'
      : s.reminders?.history_error ? '提醒結果暫時無法儲存，畫面可能未更新。' : '';
    alertUser([warning, historyWarning].filter(Boolean).join(' '));
    $('reminderTab').hidden=!s.owner;
    $('diagnosticsTab').hidden=!s.owner;
    showCompatBanner(s.reminders);
    showKeyBanner(s.reminders);
    if (s.reminders) showReminderState(s.reminders);
    drawList(items.notifications);
    $('pages').hidden=offset===0&&!items.has_more;
    $('prev').disabled=offset===0;$('next').disabled=!items.has_more;
    $('page').textContent='第 '+(offset/size+1)+' 頁';
  } catch(err) {if(seq===requestNumber){showCompatBanner();showKeyBanner();alertUser(err.message);$('captureHint').hidden=true;$('captureText').textContent='尚未連線';$('capture').className='';}}
}
const tabs = ['inbox', 'reminder', 'diagnostics', 'api', 'about'];
let enabledEdited = false;
let savedForm, pendingSave, navigating = false;
function formValues() {
  // Include dynamically added rules and controls associated via form="reminderForm".
  // The reminder switch also changes remotely, so track local edits to it separately.
  return JSON.stringify(Array.from($('reminderForm').elements)
    .filter(el => el.id !== 'reminderEnabled' && el.matches('input, textarea, select'))
    .map(el => el.type === 'checkbox' ? el.checked : el.value));
}
async function navigate(page, target) {
  if (navigating) return;
  navigating = true;
  try {
    if (!$('reminder').hidden) {
      if (pendingSave && !(await pendingSave)) return;
      if ($('reminder').inert) return;
      if (page !== 'reminder' && (enabledEdited || formValues() !== savedForm)) {
        if (!(await saveSettings())) return;
      }
    } else if (page === 'reminder') {
      fillSettings(await api('reminders/settings'));
    }
    for (const name of tabs) {
      $(name).hidden = name !== page;
      $(name+'Tab').removeAttribute('aria-current');
    }
    $(page+'Tab').setAttribute('aria-current','page');
    if (page === 'diagnostics') refreshDiagnostics();
    if (target === 'phoneSip') $('phoneSip').focus();
    else if (target) {
      const section = $(target);
      if (section.tagName === 'DETAILS') {
        section.open = true;
        section.querySelector('summary').focus({preventScroll:true});
      } else if (section.tagName === 'BUTTON') section.focus({preventScroll:true});
      section.scrollIntoView({block:'start'});
    }
  } catch (error) {
    alertUser(error.message);
  } finally {
    navigating = false;
  }
}
for (const page of tabs) $(page+'Tab').onclick = () => navigate(page);
$('jumpToWindowsHelp').onclick = event => {
  event.preventDefault();
  navigate('about', 'windowsLineHelp');
};
$('backToInbox').onclick = () => navigate('inbox', 'inboxTab');
$('dialHelp').onclick = () => navigate('diagnostics');
$('dialSettings').onclick = () => navigate('reminder', 'phoneSip');
$('jumpToKey').onclick = () => navigate('reminder', 'keyPanel');
$('jumpToProfile').onclick = () => navigate('reminder', 'profilePanel');
async function refreshDiagnostics() {
  $('recheckDial').disabled = true;
  $('dialCheckFeedback').textContent = '正在檢查本機設定。';
  try {
    const result = await api('reminders/diagnostics');
    const application = {
      installed:'已安裝', missing:'找不到 Linphone，請安裝官方桌面版並登入', unverified:'請在電腦上確認是否安裝',
    }[result.app.status];
    const destination = {
      configured:'已儲存有效格式的手機 SIP 位址', missing:'尚未設定手機 SIP 位址', invalid:'原有 SIP 位址格式有誤，請重新儲存',
    }[result.destination];
    const database = {
      ready:'可讀取', found:'已找到，等候讀取', unavailable:'找不到或無法讀取',
    }[result.database];
    const encryption = {
      none:'未加密', srtp:'SRTP', zrtp:'ZRTP', dtls:'DTLS-SRTP', unknown:'讀不到已儲存的設定',
    }[result.media.encryption];
    const mandatory = result.media.mandatory === null ? '讀不到已儲存的設定'
      : result.media.mandatory ? '已開啟' : '未開啟';
    const sdkIssue = {
      missing:'缺少 SDK 檔案，請在 Program Files 安裝官方 Linphone',
      missing_profile:'找不到帳號設定，請先登入桌面版 Linphone',
    }[result.windows_sdk];
    const dial = result.app.status === 'missing' ? '無法撥號，收件匣仍可使用'
      : result.automatic_dial === 'srtp' ? 'Linphone SDK · 強制 SRTP' : 'Linphone 桌面版撥號連結';
    const items = [
      ['目前提醒設定檔', result.incompatible_warning ? '不相容（已暫停提醒）：' + result.incompatible_warning : '格式相容'],
      ['Linphone 桌面版', result.app.version ? application + ' · ' + result.app.version : application],
      ['撥打對象', destination],
      ['通知觸發條件', result.has_rules ? '已指定 LINE 人員或群組' : '尚未指定 LINE 人員或群組'],
      ['Linphone 訊息庫', database],
      ['自動撥號', sdkIssue || dial],
      ...(result.automatic_dial === 'srtp' ? [['手機指令回覆', sdkIssue || (result.app.status === 'missing'
        ? '請先安裝 Linphone' : 'Linphone SDK · 一對一 LIME 加密')]] : []),
      ['桌面版手動通話加密', encryption],
      ['手動通話強制加密', mandatory],
    ];
    const checks = $('dialChecks');
    checks.replaceChildren(...items.flatMap(([label, value])=>[node('dt', label), node('dd', value)]));
    checks.hidden = false;
    $('dialCheckFeedback').textContent = '以上為本機設定。手機的註冊與加密狀態請在手機確認。';
    showLastDial(result.last_dial);
  } catch (error) {
    $('dialChecks').hidden = true;
    $('dialCheckFeedback').textContent = error.message;
  } finally {
    $('recheckDial').disabled = false;
  }
}
function showLastDial(attempt) {
  let text = '尚無紀錄';
  if (attempt) {
    const state = ({
      handed_off:'已交給 Linphone，請在通話紀錄確認結果',
      dialing:'正在透過 SDK 撥號或通話（強制 SRTP）',
      answered:'已接通 SRTP 通話',
      no_answer:'有響鈴，未接聽',
      rejected:'電話遭拒絕（SIP 488），請確認手機啟用 SRTP',
      cancelled:'已取消撥號',
      failed:'撥號失敗，請檢查 Linphone 安裝與預設帳號',
    })[attempt.result];
    text = stamp(attempt.at * 1000) + ' · ' + state;
  }
  if ($('lastDial').textContent !== text) $('lastDial').textContent = text;
}
$('recheckDial').onclick = refreshDiagnostics;
const resultNames = {
  off:'提醒已關閉', incompatible_settings:'設定檔不相容，已暫停提醒', waiting:'等待新通知', countdown:'正在收集同一對象或群組的通知',
  batch_expired:'已超過這批通知的送審時間', dialed:'已交給 Linphone 撥號',
  dialing:'正在透過 SDK 撥號或通話（強制 SRTP）', call_answered:'已接通 SRTP 通話', call_no_answer:'有響鈴，未接聽',
  call_rejected:'Linphone 拒絕通話（SIP 488）', call_cancelled:'已取消撥號',
  call_error:'Linphone 撥號失敗', call_failed:'Linphone 撥號失敗', cooldown:'冷靜期內已略過提醒',
  remote_on:'手機已開啟提醒', remote_off:'手機已關閉提醒', control_error:'手機指令無法儲存',
  ai_reviewing:'AI 審核中', ai_declined:'AI 未核准撥號', ai_error:'AI 審核失敗',
  key_locked:'AI 金鑰尚未解鎖', budget_exceeded:'這一批預估超過月預算，已略過送審',
  ai_busy:'AI 工作已滿，這批未送審',
};
function showReminderState(state) {
  const u = state.usage;
  if (u) {
    let summary = '暫時無法讀取本機用量。';
    if (!u.error) {
      const amount = (n) => n.toLocaleString('en-US', {maximumFractionDigits:6});
      summary = u.month+' 用量：輸入 '+amount(u.inputs)+'、輸出 '+amount(u.outputs)+' tokens。依送審時單價估算 US$'+amount(u.spent)+'。';
      if (u.unpriced) summary += ' 其中 '+amount(u.unpriced)+' tokens 送審時未填單價。';
      if (u.outstanding) summary += ' '+u.outstanding+' 筆費用待確認，預留 US$'+amount(u.reserved)+'。';
      if (u.budget && u.spent + u.reserved >= u.budget * 0.8) summary += ' 已達每月預算的 80% 或以上。';
    }
    $('usageState').textContent = summary;
  }
  const text = resultNames[state.result] || '正在啟動';
  $('reminderState').textContent = state.pending ? text + '（'+state.pending+' 批）' : text;
  const aiVerdict = $('aiVerdict');
  const aiError = state.last_ai_error;
  aiVerdict.hidden = !aiError && typeof state.last_verdict !== 'boolean';
  if (aiError) {
    aiVerdict.textContent = stamp(aiError.at * 1000) + ' · 審核失敗。' + aiError.message;
  } else {
    aiVerdict.textContent = state.last_verdict ? '最近審核：是，需即時處理' : '最近審核：否，無須即時處理';
  }
  if (!enabledEdited) $('reminderEnabled').checked=state.enabled;
  $('controlState').textContent = ({
    ready:'Linphone 訊息庫可讀取', unavailable:'找不到或無法讀取 Linphone 訊息庫', starting:'正在連接 Linphone 訊息',
  })[state.control] || '';
  const reply = {
    busy:'手機指令已處理，回覆佇列已滿', sending:'正在傳送 Linphone 回覆', accepted:'Linphone 伺服器已接受回覆',
    failed:'Linphone 未確認回覆，請查看手機對話', unsupported:'此系統未提供 Linphone 自動回覆',
  }[state.control_reply];
  $('controlReplyState').hidden = !reply;
  $('controlReplyState').textContent = reply || '';
  showLastDial(state.last_dial);
}
function appendCallMode(container, policy) {
  container.append($('callMode').content.cloneNode(true));
  container.querySelector('.call-mode').value = policy.call_mode ?? 'off';
  const toggle = container.querySelector('.keywords-enabled');
  const words = container.querySelector('.keywords');
  words.value = (policy.keywords || []).join('\n');
  toggle.checked = policy.keywords_enabled ?? false;
  toggle.onchange = () => {
    words.disabled = container.querySelector('.keyword-list').hidden = !toggle.checked;
    container.querySelector('.mode-label').textContent = toggle.checked ? '未命中關鍵字時' : '撥號方式';
  };
  toggle.onchange();
}
function tokenizeKeyword(expression) {
  const s = expression.trim();
  const tokens = [];
  let termStart = null, termEnd = null;
  const flushTerm = () => {
    if (termStart !== null) {
      tokens.push(['TERM', s.slice(termStart, termEnd), false]);
      termStart = termEnd = null;
    }
  };
  for (let i = 0; i < s.length;) {
    const ch = s[i];
    if (/\s/.test(ch)) {
      i += 1;
    } else if (ch === '(') {
      flushTerm();
      tokens.push(['LPAREN', '(', false]);
      i += 1;
    } else if (ch === ')') {
      flushTerm();
      tokens.push(['RPAREN', ')', false]);
      i += 1;
    } else if (ch === '"' && termStart === null) {
      const end = s.indexOf('"', i + 1);
      if (end === -1) throw new Error('引號未成對關閉；關鍵字直接輸入即可，不需加引號');
      if (end + 1 < s.length && !/\s/.test(s[end + 1]) && s[end + 1] !== '(' && s[end + 1] !== ')') {
        throw new Error('引號後方請留空白或接半形括號；一般關鍵字不需加引號');
      }
      const inner = s.slice(i + 1, end);
      if (!inner.trim()) throw new Error('引號內的關鍵字不可為空白；一般關鍵字不需加引號');
      tokens.push(['TERM', inner, true]);
      i = end + 1;
    } else {
      let j = i;
      while (j < s.length && !/\s/.test(s[j]) && s[j] !== '(' && s[j] !== ')') j += 1;
      const word = s.slice(i, j);
      const upper = word.toUpperCase();
      if (upper === 'AND' || upper === 'OR' || upper === 'NOT') {
        flushTerm();
        tokens.push([upper, upper, false]);
      } else {
        if (termStart === null) termStart = i;
        termEnd = j;
      }
      i = j;
    }
  }
  flushTerm();
  return tokens;
}
function unexpectedKeywordToken(kind) {
  if (kind === 'NOT') return 'NOT 前方請加上 AND（例如：緊急 AND NOT 測試）';
  if (kind === 'LPAREN') return '括號前方請加上 AND 或 OR';
  return '兩個條件之間請加上 AND 或 OR';
}
function validateKeywordExpression(expression) {
  const snippet = expression.trim();
  if ([...snippet].length > 100) throw new Error(`每行關鍵字條件須為 1 至 100 個字（「${snippet.slice(0, 20)}…」過長）`);
  try {
    const tokens = tokenizeKeyword(snippet);
    if (!tokens.length) throw new Error('關鍵字不可為空白');
    if (tokens.length > 1) {
      for (const [kind, value, quoted] of tokens) {
        if (kind === 'TERM' && !quoted) {
          const openFull = (value.match(/（/g) || []).length;
          const closeFull = (value.match(/）/g) || []).length;
          if (openFull !== closeFull) throw new Error('優先順序請使用半形括號 ( )，勿使用全形括號（ ）');
        }
      }
    }
    let pos = 0;
    const peek = () => (pos < tokens.length ? tokens[pos] : null);
    const parseOr = () => {
      parseAnd();
      while (peek()?.[0] === 'OR') { pos += 1; parseAnd(); }
    };
    const parseAnd = () => {
      parseNot();
      while (peek()?.[0] === 'AND') { pos += 1; parseNot(); }
    };
    const parseNot = () => {
      if (peek()?.[0] === 'NOT') { pos += 1; parseNot(); return; }
      parsePrimary();
    };
    const parsePrimary = () => {
      const tok = peek();
      if (!tok) {
        const prev = tokens[pos - 1][0];
        if (prev === 'LPAREN') throw new Error('半形括號未成對關閉，請補上 )');
        if (prev === 'NOT') throw new Error('NOT 後方請填寫要排除的關鍵字或括號條件');
        throw new Error(`${prev} 後方請填寫關鍵字或括號條件`);
      }
      const [kind] = tok;
      if (kind === 'LPAREN') {
        pos += 1;
        if (peek()?.[0] === 'RPAREN') throw new Error('半形括號 ( ) 內請填寫關鍵字條件');
        parseOr();
        const closing = peek();
        if (!closing) throw new Error('半形括號未成對關閉，請補上 )');
        if (closing[0] !== 'RPAREN') throw new Error(unexpectedKeywordToken(closing[0]));
        pos += 1;
        return;
      }
      if (kind === 'TERM') { pos += 1; return; }
      if (kind === 'RPAREN') {
        if (pos === 0) throw new Error('半形括號未成對，開頭不可為 )');
        throw new Error(`${tokens[pos - 1][0]} 後方請填寫關鍵字，不可直接接 )`);
      }
      if (pos === 0 || tokens[pos - 1][0] === 'LPAREN') throw new Error(`條件開頭不可為 ${kind}`);
      throw new Error(`${tokens[pos - 1][0]} 後方不可直接接 ${kind}，請填寫關鍵字`);
    };
    parseOr();
    if (pos < tokens.length) {
      const nextKind = tokens[pos][0];
      if (nextKind === 'RPAREN') throw new Error('半形括號未成對，有多餘的 )');
      throw new Error(unexpectedKeywordToken(nextKind));
    }
  } catch (err) {
    throw new Error(`關鍵字條件「${snippet}」語法錯誤：${err.message}`);
  }
}
function focusField(field) {
  let details = field.closest('details:not([open])');
  while (details) {
    details.open = true;
    details = details.parentElement.closest('details:not([open])');
  }
  if (!field.disabled && !field.closest('[hidden]')) field.focus();
}
function readCallMode(container) {
  const mode = {call_mode:container.querySelector('.call-mode').value};
  const toggle = container.querySelector('.keywords-enabled');
  const wordsInput = container.querySelector('.keywords');
  const keywords = Array.from(new Set(wordsInput.value.split('\n').map(s => s.trim()).filter(Boolean)));
  if (toggle.checked && !keywords.length && !toggle.matches(':disabled')) {
    focusField(wordsInput);
    throw new Error('開啟關鍵字過濾時，請至少輸入一個關鍵字或布林條件。');
  }
  if (keywords.length > 100) {
    focusField(wordsInput);
    throw new Error('關鍵字條件最多 100 行。');
  }
  for (const line of keywords) {
    try {
      validateKeywordExpression(line);
    } catch (err) {
      focusField(wordsInput);
      throw err;
    }
  }
  return keywords.length ? {...mode, keywords_enabled:toggle.checked, keywords} : mode;
}
function appendRuleTiming(row, policy, inheritance) {
  const timing = $('ruleTiming').content.firstElementChild.cloneNode(true);
  timing.querySelector('.timing-inheritance').textContent = inheritance;
  timing.querySelector('.timing-delay').value = policy.delay_seconds ?? '';
  timing.querySelector('.timing-poll').value = policy.poll_seconds ?? '';
  row.append(timing);
}
function appendMember(list, name='', policy={}) {
  const row = $('groupMemberRule').content.firstElementChild.cloneNode(true);
  const nameInput = row.querySelector('.member-name');
  nameInput.value = name;
  appendCallMode(row.querySelector('.member-mode'), policy);
  row.querySelector('.member-prompt').value = policy.prompt || '';
  appendRuleTiming(row, policy, '留空沿用所屬群組的時間設定。');
  row.querySelector('.remove-member').onclick = () => row.remove();
  list.append(row);
  return nameInput;
}
function fillGroupProfile(container, policy={}) {
  const profile = $('groupProfile').content.firstElementChild.cloneNode(true);
  const group = profile.querySelector('.group-enabled');
  const members = profile.querySelector('.members-enabled');
  const groupFields = profile.querySelector('.group-fields');
  const memberFields = profile.querySelector('.member-fields');
  const list = profile.querySelector('.member-list');
  group.checked = policy.group_enabled ?? false;
  members.checked = policy.members_enabled ?? !!Object.keys(policy.members || {}).length;
  appendCallMode(groupFields, policy);
  for (const [name, member] of Object.entries(policy.members || {})) appendMember(list, name, member);
  group.onchange = () => {groupFields.disabled = !group.checked;};
  group.onchange();
  memberFields.disabled = !members.checked;
  members.onchange = () => {
    memberFields.disabled = !members.checked;
    if (members.checked && !list.children.length) appendMember(list).focus();
  };
  profile.querySelector('.add-member').onclick = () => appendMember(list).focus();
  container.append(profile);
}
function fillGroupOptions(row, policy) {
  row.querySelector('.person-mode').hidden = true;
  const dayProfile = row.querySelector('.day-profile');
  dayProfile.hidden = false;
  fillGroupProfile(dayProfile, policy);
  const options = row.querySelector('.group-options');
  const schedule = policy.schedule;
  const toggle = options.querySelector('.schedule-enabled');
  const fieldset = options.querySelector('.schedule-settings');
  fillGroupProfile(options.querySelector('.schedule-profile'), schedule);
  toggle.checked = !!schedule;
  if (schedule) {
    options.open = true;
    options.querySelector('.schedule-start').value = schedule.start;
    options.querySelector('.schedule-end').value = schedule.end;
  }
  toggle.onchange = () => {fieldset.disabled = fieldset.hidden = !toggle.checked;};
  toggle.onchange();
  options.hidden = false;
}
function appendRule(list, label, name='', prompt='', policy={}) {
  const row = $('notificationRule').content.firstElementChild.cloneNode(true);
  const nameInput = row.querySelector('.rule-name');
  row.querySelector('.rule-name-label').textContent = label;
  nameInput.value = name;
  row.querySelector('.rule-prompt').value = prompt;
  row.querySelector('.remove-rule').onclick = () => row.remove();
  if (list === 'groupRules') fillGroupOptions(row, policy);
  else appendCallMode(row.querySelector('.person-mode'), policy);
  appendRuleTiming(row, policy, '留空沿用上方的共用預設。');
  $(list).append(row);
  return nameInput;
}
function fillRules(list, label, names, prompts, policies) {
  $(list).replaceChildren();
  for (const name of names) {
    const prompt = Object.hasOwn(prompts, name) ? prompts[name] : '';
    appendRule(list, label, name, prompt, policies[name]);
  }
}
function readRuleTiming(row) {
  const timing = row.querySelector(':scope > .rule-timing');
  const overrides = {};
  for (const [field, selector] of [['delay_seconds', '.timing-delay'], ['poll_seconds', '.timing-poll']]) {
    const input = timing.querySelector(selector);
    if (input.value !== '') overrides[field] = Number(input.value);
  }
  return overrides;
}
function readMembers(list, enabled) {
  const entries = Array.from(list.children, row => [
    row.querySelector('.member-name').value.trim(),
    {...readCallMode(row.querySelector('.member-mode')), ...readRuleTiming(row), prompt:row.querySelector('.member-prompt').value.trim()},
  ]).filter(([name]) => enabled || name);
  const names = entries.map(([name]) => name);
  if (names.includes('') || new Set(names).size !== names.length) {
    throw new Error('請填寫完整的群組傳訊者名稱，同一時段不可重複。');
  }
  return Object.fromEntries(entries);
}
function readGroupProfile(container) {
  const membersEnabled = container.querySelector('.members-enabled').checked;
  return {
    ...readCallMode(container.querySelector('.group-fields')),
    group_enabled:container.querySelector('.group-enabled').checked,
    members_enabled:membersEnabled,
    members:readMembers(container.querySelector('.member-list'), membersEnabled),
  };
}
function readGroupPolicy(row) {
  const policy = readGroupProfile(row.querySelector('.day-profile'));
  if (row.querySelector('.schedule-enabled').checked) {
    policy.schedule = {
      ...readGroupProfile(row.querySelector('.schedule-profile')),
      start:row.querySelector('.schedule-start').value,
      end:row.querySelector('.schedule-end').value,
    };
  }
  return policy;
}
function readRules(list) {
  const rules = Array.from($(list).children, row => [
    row.querySelector('.rule-name').value.trim(),
    row.querySelector('.rule-prompt').value.trim(),
    {...(list === 'groupRules' ? readGroupPolicy(row) : readCallMode(row.querySelector('.person-mode'))), ...readRuleTiming(row)},
  ]);
  if (rules.some(([name]) => !name)) throw new Error('請填寫完整的 LINE 人員或群組名稱。');
  const names = rules.map(([name]) => name);
  if (new Set(names).size !== names.length) throw new Error('同一類型的 LINE 名稱只能設定一次。');
  return [names, Object.fromEntries(rules.filter(([, prompt]) => prompt).map(([name, prompt])=>[name, prompt])),
    Object.fromEntries(rules.map(([name, , policy])=>[name, policy]))];
}
let defaultRule = '', defaultSystemPrompt = '';
function customPrompt(id, fallback) {
  const text = $(id).value.trim();
  return text === fallback ? '' : text;
}
function showPromptSources() {
  const customRule = customPrompt('aiRule', defaultRule);
  $('ruleSource').textContent = customRule ? '自訂' : '使用預設';
  $('rulePreview').hidden = !customRule;
  $('systemSource').textContent = customPrompt('aiSystemPrompt', defaultSystemPrompt) ? '自訂' : '使用預設';
}
function setSystemEditing(editing) {
  $('editSystemPrompt').checked = editing;
  $('aiSystemPrompt').readOnly = !editing;
  $('resetSystemPrompt').disabled = !editing;
}
function fillPreferences(s) {
  enabledEdited=false;
  $('reminderEnabled').checked=s.enabled;
  fillRules('senderRules', 'LINE 人員名稱', s.senders, s.sender_prompts, s.sender_policies);
  fillRules('groupRules', 'LINE 群組名稱', s.groups, s.group_prompts, s.group_policies);
  $('phoneName').value=s.phone_name;
  $('phoneSip').value=s.phone_sip;
  $('desktopSip').value=s.desktop_sip;
  $('callDelay').value=s.delay_seconds;
  $('callCooldown').value=s.cooldown_seconds;
  $('aiEnabled').checked=s.ai_enabled;
  $('aiModel').value=s.ai_model;
  $('aiRule').value=s.ai_rule || defaultRule;
  $('aiSystemPrompt').value=s.ai_system_prompt || defaultSystemPrompt;
  setSystemEditing(false);
  showPromptSources();
  $('pollSeconds').value=s.poll_seconds;
  $('lookbackMinutes').value=s.lookback_minutes ?? '';
  $('lookbackMinutes').disabled=s.lookback_minutes == null;
  $('lookbackRestart').hidden=s.lookback_minutes != null;
  $('monthlyBudget').value=s.monthly_budget;
  $('inputPrice').value=s.input_price;
  $('outputPrice').value=s.output_price;
}
const SETTINGS_FORMAT_VERSION = 2;
let currentProfiles = [];
function collectFormSettings() {
  if (!$('reminderForm').reportValidity()) {
    throw new Error('請先修正表單中標示的欄位。');
  }
  const [senders, sender_prompts, sender_policies] = readRules('senderRules');
  const [groups, group_prompts, group_policies] = readRules('groupRules');
  return {
    format_version:SETTINGS_FORMAT_VERSION,
    enabled:$('reminderEnabled').checked, senders, sender_prompts, sender_policies,
    groups, group_prompts, group_policies,
    phone_name:$('phoneName').value, desktop_sip:$('desktopSip').value, phone_sip:$('phoneSip').value,
    delay_seconds:Number($('callDelay').value),
    cooldown_seconds:Number($('callCooldown').value),
    ai_enabled:$('aiEnabled').checked,
    ai_model:$('aiModel').value, ai_rule:customPrompt('aiRule', defaultRule),
    ai_system_prompt:defaultSystemPrompt ? customPrompt('aiSystemPrompt', defaultSystemPrompt) : undefined,
    poll_seconds:Number($('pollSeconds').value),
    lookback_minutes:$('lookbackMinutes').disabled ? undefined : Number($('lookbackMinutes').value),
    monthly_budget:Number($('monthlyBudget').value), input_price:Number($('inputPrice').value),
    output_price:Number($('outputPrice').value),
  };
}
function showCompatBanner(state) {
  const banner = $('compatBanner');
  const warning = state?.incompatible_warning;
  banner.hidden = !warning;
  if (!warning) return;
  const message = '目前磁碟上的提醒設定檔與新版不相容（' + warning + '），程式已先暫停電話提醒以避免誤撥。請按「一鍵清空設定」或載入相容方案。';
  if ($('compatBannerText').textContent !== message) $('compatBannerText').textContent = message;
}
function updateProfileSelectionUI() {
  const select = $('profileSelect');
  const chosen = currentProfiles.find(item => item.name === select.value);
  const incompatibleCount = currentProfiles.filter(item => !item.compatible).length;
  const notice = $('profileCompatNotice');
  $('loadProfile').disabled = !chosen || !chosen.compatible;
  $('deleteProfile').disabled = !chosen;
  if (chosen && !chosen.compatible) {
    notice.textContent = `設定方案「${chosen.name}」與目前版本不相容：${chosen.reason}。已停用載入，請刪除此舊方案或重新建立。`;
    notice.hidden = false;
  } else if (incompatibleCount > 0) {
    notice.textContent = `提前提醒：偵測到 ${incompatibleCount} 個不相容的設定方案（已在選單標示「不相容」），選取後可查看詳細原因或刪除。`;
    notice.hidden = false;
  } else {
    notice.textContent = '';
    notice.hidden = true;
  }
  if (chosen && chosen.compatible) {
    $('profileName').value = chosen.name;
  }
}
function fillProfiles(profiles=[], selectedName='') {
  currentProfiles = Array.isArray(profiles) ? profiles : [];
  const select = $('profileSelect');
  select.replaceChildren();
  if (!currentProfiles.length) {
    select.append(node('option', '（尚無已儲存的設定方案）'));
    select.firstElementChild.value = '';
    select.disabled = true;
    updateProfileSelectionUI();
    return;
  }
  select.disabled = false;
  const placeholder = node('option', '— 請選擇要載入的設定方案 —');
  placeholder.value = '';
  select.append(placeholder);
  for (const item of currentProfiles) {
    const opt = node('option', item.compatible ? item.name : `${item.name}（不相容）`);
    opt.value = item.name;
    select.append(opt);
  }
  if (selectedName && currentProfiles.some(item => item.name === selectedName)) {
    select.value = selectedName;
  } else {
    select.value = '';
  }
  updateProfileSelectionUI();
}
function fillSettings(result, selectedProfile='') {
  defaultRule = result.default_rule;
  // Static assets can update while the previous Python process is still running.
  defaultSystemPrompt = result.default_system_prompt || '';
  $('restartNotice').hidden = Boolean(defaultSystemPrompt);
  $('systemPromptPanel').hidden = !defaultSystemPrompt;
  $('defaultPromptPreview').textContent = defaultRule;
  fillPreferences(result.settings);
  savedForm = formValues();
  $('saveError').hidden = true;
  fillProfiles(result.profiles, selectedProfile || $('profileSelect').value);
  showCompatBanner(result);
  showKeyState(result);
  showReminderState(result);
}
function showKeyBanner(state) {
  const banner=$('keyBanner');
  const aiEnabled=state?.ai_enabled;
  banner.hidden=!state?.key_supported || typeof aiEnabled !== 'boolean';
  if (banner.hidden) return;
  const mode=state.key_unlocked ? 'unlocked' : aiEnabled ? 'locked' : 'off';
  const message={
    locked:'OpenAI 金鑰尚未解鎖。每次重新啟動程式後，都要解鎖一次才能使用 AI 審核。',
    unlocked:'OpenAI 金鑰已解鎖',
    off:'OpenAI 審核未啟用',
  }[mode];
  banner.dataset.state=mode;
  $('jumpToKey').hidden=mode !== 'locked';
  const text=$('keyBannerText');
  if (text.textContent !== message) text.textContent=message;
}
function showKeyState(result) {
  showKeyBanner(result);
  $('keyForm').querySelectorAll('input, button').forEach(el=>{el.disabled=!result.key_supported;});
  $('unlockKey').disabled = !result.key_supported || !result.settings?.ai_enabled || result.key_saved === false || result.key_unlocked;
  $('lockKey').disabled = !result.key_unlocked;
  $('deleteKey').disabled = !result.key_supported || result.key_saved === false;
  $('keyState').textContent = !result.key_supported ? '此系統尚未接入金鑰儲存。'
    : result.key_unlocked ? '本次執行已解鎖。'
    : result.key_saved === null ? '目前無法查詢金鑰。'
    : !result.key_saved ? '尚未儲存金鑰。'
    : result.settings?.ai_enabled ? '金鑰已儲存。請按「解鎖金鑰」。'
    : '金鑰已儲存。請勾選上方的「允許這台電腦使用 OpenAI 審核」，再到頁面底部按「儲存提醒設定」。';
}
$('addSender').onclick=()=>appendRule('senderRules', 'LINE 人員名稱').focus();
$('addGroup').onclick=()=>appendRule('groupRules', 'LINE 群組名稱').focus();
$('aiRule').oninput = $('aiSystemPrompt').oninput = showPromptSources;
$('editSystemPrompt').onchange = e => setSystemEditing(e.target.checked);
$('resetPrompt').onclick = () => {
  $('aiRule').value = defaultRule;
  showPromptSources();
  $('aiRule').focus();
};
$('resetSystemPrompt').onclick = () => {
  $('aiSystemPrompt').value = defaultSystemPrompt;
  setSystemEditing(false);
  showPromptSources();
};
$('reminderEnabled').onchange=()=>{enabledEdited=true;};
$('reminder').addEventListener('invalid', e=>{
  const field=e.target;
  const form=$('reminderForm');
  if (field.form !== form) return;
  const firstInvalid=Array.from(form.elements).find(control=>control.willValidate && !control.validity.valid);
  if (field !== firstInvalid) return;
  let details=field.closest('details:not([open])');
  while (details) {
    details.open=true;
    details=details.parentElement.closest('details:not([open])');
  }
  const label=field.labels?.[0]?.textContent.trim();
  $('settingsFeedback').textContent=label ? `請檢查「${label}」。${field.validationMessage}` : field.validationMessage;
}, true);
$('profileSelect').onchange = () => {
  $('profileFeedback').textContent = '';
  updateProfileSelectionUI();
};
$('saveProfile').onclick = async () => {
  const name = $('profileName').value.trim();
  if (!name) {
    $('profileName').focus();
    $('profileFeedback').textContent = '請先輸入設定方案名稱（例如：平日值班、休假模式）。';
    return;
  }
  const exists = currentProfiles.some(item => item.name === name);
  if (exists && !confirm(`設定方案「${name}」已存在，確定要覆蓋它嗎？`)) return;
  $('saveProfile').disabled = true;
  $('profileFeedback').textContent = '正在儲存設定方案…';
  try {
    const settings = collectFormSettings();
    const result = await api('reminders/profiles', 'POST', {action:'save', name, settings, overwrite:exists});
    ++requestNumber;
    fillProfiles(result.profiles, result.saved_profile || name);
    $('profileFeedback').textContent = `已另存設定方案「${result.saved_profile || name}」。按「儲存提醒設定」、檢查撥號環境或切換分頁時，會套用表單中的變更。`;
  } catch (error) {
    $('profileFeedback').textContent = error.message;
    $('settingsFeedback').textContent = error.message;
  } finally {
    $('saveProfile').disabled = false;
  }
};
$('loadProfile').onclick = async () => {
  const name = $('profileSelect').value;
  const chosen = currentProfiles.find(item => item.name === name);
  if (!chosen) return;
  if (!chosen.compatible) {
    updateProfileSelectionUI();
    return;
  }
  $('reminder').inert = true;
  $('profileFeedback').textContent = `正在載入並套用「${name}」…`;
  try {
    const result = await api('reminders/profiles', 'POST', {action:'load', name});
    ++requestNumber;
    fillSettings(result, name);
    const msg = `已載入並套用設定方案「${name}」。`;
    $('profileFeedback').textContent = msg;
    $('settingsFeedback').textContent = msg;
  } catch (error) {
    $('profileFeedback').textContent = error.message;
    $('settingsFeedback').textContent = error.message;
  } finally {
    $('reminder').inert = false;
    updateProfileSelectionUI();
  }
};
$('deleteProfile').onclick = async () => {
  const name = $('profileSelect').value;
  if (!name || !confirm(`確定要刪除設定方案「${name}」嗎？（目前生效中的提醒設定不會受影響。）`)) return;
  $('deleteProfile').disabled = true;
  try {
    const result = await api('reminders/profiles', 'POST', {action:'delete', name});
    ++requestNumber;
    if ($('profileName').value.trim() === name) $('profileName').value = '';
    fillProfiles(result.profiles, '');
    $('profileFeedback').textContent = `已刪除設定方案「${name}」。`;
  } catch (error) {
    $('profileFeedback').textContent = error.message;
  } finally {
    updateProfileSelectionUI();
  }
};
async function resetCurrentSettings() {
  if (!confirm('確定要一鍵清空目前的提醒設定並恢復為預設值嗎？\n（電話提醒將立即關閉；已另存的設定方案與鑰匙圈金鑰不會被刪除。）')) return;
  $('reminder').inert = true;
  $('settingsFeedback').textContent = $('profileFeedback').textContent = '正在清空目前設定…';
  try {
    const result = await api('reminders/settings/reset', 'POST', {});
    ++requestNumber;
    fillSettings(result, '');
    const msg = '已清空目前提醒設定並恢復為預設值。';
    $('settingsFeedback').textContent = msg;
    $('profileFeedback').textContent = msg;
  } catch (error) {
    $('settingsFeedback').textContent = error.message;
    $('profileFeedback').textContent = error.message;
  } finally {
    $('reminder').inert = false;
  }
}
$('resetSettingsTop').onclick = resetCurrentSettings;
$('resetSettingsBottom').onclick = resetCurrentSettings;
async function persistSettings() {
  $('saveError').hidden = true;
  $('settingsFeedback').textContent = '正在儲存提醒設定。';
  try {
    const data = collectFormSettings();
    $('reminder').inert = true;
    const result = await api('reminders/settings', 'POST', data);
    ++requestNumber;
    fillSettings(result);
    $('settingsFeedback').textContent = '已儲存設定。';
    return true;
  } catch (error) {
    $('saveError').textContent = $('settingsFeedback').textContent = '尚未儲存，已保留輸入內容。' + error.message;
    $('saveError').hidden = false;
    return false;
  } finally {
    $('reminder').inert = false;
  }
}
function saveSettings() {
  if (!pendingSave) pendingSave = persistSettings().finally(() => { pendingSave = null; });
  return pendingSave;
}
$('reminderForm').onsubmit = e => {
  e.preventDefault();
  return saveSettings();
};
$('exportRules').onclick = async () => {
  try {
    const {settings} = await api('reminders/settings');
    const blob = new Blob([JSON.stringify(settings, null, 2)], {type:'application/json'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'reminder_settings.private.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { $('settingsFeedback').textContent=error.message; }
};
$('importRules').onchange = async e => {
  const file = e.target.files[0];
  if (!file) return;
  $('reminder').inert = true;
  try {
    if (file.size > 1048576) throw new Error('設定檔超過 1 MiB。');
    let parsed;
    try {
      parsed = JSON.parse(await file.text());
    } catch {
      throw new Error('匯入檔案不相容：不是有效的 JSON 格式。');
    }
    const validated = await api('reminders/settings/preview','POST',parsed);
    fillPreferences(validated);
    enabledEdited = true;
    $('settingsFeedback').textContent='檔案相容，已載入預覽。請核對提醒開關、手機帳號和系統提示詞。儲存、檢查撥號環境或切換分頁時會套用設定。';
  } catch (error) {
    const msg = error.message.startsWith('匯入檔案不相容') ? error.message : `匯入檔案不相容：${error.message}（未套用任何變更）`;
    $('settingsFeedback').textContent = msg;
    $('profileFeedback').textContent = msg;
  }
  finally { $('reminder').inert = false; e.target.value=''; }
};
async function manageKey(action) {
  const data={action};
  if (action==='save') data.key=$('openAiKey').value.trim();
  $('openAiKey').value='';
  const inputs=$('keyForm').querySelectorAll('input, button');
  inputs.forEach(el=>{el.disabled=true;});
  $('keyState').textContent=action==='unlock' ? '正在解鎖金鑰。若出現鑰匙圈對話框，請選「允許一次」。' : '正在處理金鑰。';
  try {
    const result=await api('reminders/key','POST',data);
    ++requestNumber;
    showKeyState(result);
  }
  catch (error) {
    inputs.forEach(el=>{el.disabled=false;});
    $('keyState').textContent=error.message;
  }
}
$('keyForm').onsubmit=e=>{e.preventDefault();manageKey('save');};
$('unlockKey').onclick=()=>manageKey('unlock');
$('lockKey').onclick=()=>manageKey('lock');
$('deleteKey').onclick=()=>manageKey('delete');
$('refresh').onclick=refresh;
for(const id of ['app','state'])$(id).onchange=()=>{offset=0;refresh();};
$('search').oninput=()=>{offset=0;clearTimeout(delay);delay=setTimeout(refresh,180);};
$('prev').onclick=()=>{offset=Math.max(0,offset-size);refresh();};$('next').onclick=()=>{offset+=size;refresh();};
$('login').onsubmit=e=>{e.preventDefault();token=$('tokenInput').value.trim();sessionStorage.setItem('line_unreadcall_session',token);$('tokenInput').value='';$('state').value='';$('state').hidden=true;offset=0;refresh();};
$('apiUrl').textContent=location.origin+'/api/v1';
async function copyValue(isKey) {
  try {
    const value=isKey?(await api('local-key','POST',{})).token:$('apiUrl').textContent;
    await navigator.clipboard.writeText(value);$('copyState').textContent=isKey?'金鑰已複製。':'位址已複製。';
  } catch { $('copyState').textContent=isKey?'請從「資料／憑證／local-api.token」取得唯讀金鑰。':'請選取上方位址並複製。'; }
}
$('copyKey').onclick=()=>copyValue(true);$('copyUrl').onclick=()=>copyValue(false);
refresh();setInterval(()=>{if(!document.hidden)refresh();},5000);

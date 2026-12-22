const porId = (id) => document.getElementById(id);

let estadoAtual = null;
let filtroEstado = 'todos';
let timerPoll = null;

async function api(url, metodo = 'GET', corpo = undefined) {
  const opcoes = {method: metodo, headers: {Accept: 'application/json'}};
  if (corpo !== undefined) {
    opcoes.headers['Content-Type'] = 'application/json';
    opcoes.body = JSON.stringify(corpo);
  }
  const resp = await fetch(url, opcoes);
  const texto = await resp.text();
  let dados = null;
  if (texto) {
    try { dados = JSON.parse(texto); } catch (_) { dados = {detail: texto}; }
  }
  if (!resp.ok) {
    const msg = dados && typeof dados.detail === 'string'
      ? dados.detail
      : `Erro HTTP ${resp.status} ao comunicar com o servidor local.`;
    throw new Error(msg);
  }
  return dados;
}

function avisar(id, texto, erro = false) {
  const el = porId(id);
  if (!el) return;
  el.textContent = texto;
  el.hidden = !texto;
  el.classList.toggle('erro', Boolean(erro));
}

function formatarMes(ym) {
  if (!ym || !/^\d{4}-\d{2}$/.test(ym)) return ym || '—';
  return `${ym.slice(5, 7)}/${ym.slice(0, 4)}`;
}

function formatarDataHora(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('pt-BR', {dateStyle: 'short', timeStyle: 'short'});
}

function classeBadgeStatus(status) {
  if (['baixado_validado', 'pago', 'anexado', 'em_dia_confirmado', 'concluida'].includes(status)) {
    return 'estado-ok';
  }
  if (['divergencia', 'falha_consulta', 'autenticacao_necessaria', 'erro', 'cancelada'].includes(status)) {
    return 'estado-erro';
  }
  return 'estado-aviso';
}

function preencherConfig(cfg) {
  if (!cfg) return;
  porId('cfg-horarios').value = Array.isArray(cfg.horarios) ? cfg.horarios.join(', ') : '';
  porId('cfg-lote-inicial').value = cfg.lote_inicial ?? 5;
  porId('cfg-lote-max').value = cfg.lote_max ?? 15;
  porId('cfg-tentativas').value = cfg.max_tentativas ?? 2;
  porId('cfg-espera').value = cfg.espera_base_seg ?? 2;
  const chkPiloto = porId('cfg-piloto-aprovado');
  const chkAgend = porId('cfg-agendamento');
  chkPiloto.checked = Boolean(cfg.piloto_aprovado);
  chkAgend.checked = Boolean(cfg.agendamento_ativo);
  chkAgend.disabled = !chkPiloto.checked;
}

function filtrarTarefas(tarefas) {
  if (filtroEstado === 'todos') return tarefas;
  if (filtroEstado === 'revisao') {
    return tarefas.filter((t) =>
      ['divergencia', 'falha_consulta', 'nao_localizado', 'autenticacao_necessaria'].includes(t.status)
    );
  }
  if (filtroEstado === 'concluidos_sl') {
    return tarefas.filter((t) => ['pago', 'anexado'].includes(t.status));
  }
  return tarefas.filter((t) => t.status === filtroEstado);
}

function renderizarTabela(rodada, rotulos) {
  const tbody = porId('op-tabela-tarefas');
  tbody.replaceChildren();
  const lista = rodada ? filtrarTarefas(rodada.tarefas || []) : [];
  if (!lista.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 7;
    td.className = 'vazio';
    td.textContent = rodada
      ? 'Nenhuma tarefa corresponde ao filtro selecionado.'
      : 'Nenhuma tarefa na fila atual.';
    tr.append(td);
    tbody.append(tr);
    return;
  }

  for (const t of lista) {
    const tr = document.createElement('tr');

    const tdCondo = document.createElement('td');
    tdCondo.textContent = t.condominio;
    tr.append(tdCondo);

    const tdMat = document.createElement('td');
    const codeMat = document.createElement('code');
    codeMat.textContent = t.matricula;
    tdMat.append(codeMat);
    tr.append(tdMat);

    const tdSl = document.createElement('td');
    const paga = formatarMes(t.ultima_ref_paga);
    const anx = formatarMes(t.ultima_ref_anexada);
    const desp = t.despesa_id ? ` · #${t.despesa_id}` : '';
    tdSl.textContent = `Paga: ${paga} · Anex.: ${anx} (${t.anexo_status})${desp}`;
    tr.append(tdSl);

    const tdRef = document.createElement('td');
    const refTxt = formatarMes(t.referencia_pdf || t.referencia_esperada);
    const vencTxt = t.vencimento_pdf || t.vencimento_esperado || '—';
    tdRef.textContent = `${refTxt} · ${vencTxt}`;
    tr.append(tdRef);

    const tdVal = document.createElement('td');
    tdVal.textContent = t.valor_portal || t.valor_esperado || '—';
    tr.append(tdVal);

    const tdSt = document.createElement('td');
    const pill = document.createElement('span');
    pill.className = `estado ${classeBadgeStatus(t.status)}`;
    pill.textContent = (rotulos && rotulos[t.status]) || t.status;
    tdSt.append(pill);
    tr.append(tdSt);

    const tdMot = document.createElement('td');
    const divMot = document.createElement('div');
    divMot.textContent = t.motivo || '—';
    tdMot.append(divMot);
    if (t.caminho_local) {
      const small = document.createElement('small');
      small.className = 'op-caminho';
      small.textContent = t.caminho_local;
      tdMot.append(small);
    }
    tr.append(tdMot);

    tbody.append(tr);
  }
}

function renderizarEventos(eventos) {
  const ul = porId('op-lista-eventos');
  ul.replaceChildren();
  if (!eventos || !eventos.length) {
    const li = document.createElement('li');
    li.textContent = 'Sem eventos registrados nesta rodada.';
    ul.append(li);
    return;
  }
  for (const ev of eventos) {
    const li = document.createElement('li');
    const strong = document.createElement('strong');
    strong.textContent = `[${ev.tipo}] `;
    const span = document.createElement('span');
    span.textContent = `${ev.detalhe} (${formatarDataHora(ev.criado_em)})`;
    li.append(strong, span);
    ul.append(li);
  }
}

function renderizarHistorico(historico) {
  const ul = porId('op-lista-historico');
  ul.replaceChildren();
  if (!historico || !historico.length) {
    const li = document.createElement('li');
    li.textContent = 'Nenhuma rodada registrada.';
    ul.append(li);
    return;
  }
  for (const r of historico) {
    const li = document.createElement('li');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'secundario op-hist-btn';
    btn.textContent = `${formatarMes(r.mes_referencia)} · ${r.modo} · ${r.status} (${r.concluidas}/${r.total_tarefas})`;
    btn.addEventListener('click', () => carregarRodadaEspecifica(r.id));
    const dt = document.createElement('small');
    dt.textContent = ` ${formatarDataHora(r.criada_em)}`;
    li.append(btn, dt);
    ul.append(li);
  }
}

function aplicarStatus(dados) {
  estadoAtual = dados;
  const rodada = dados.rodada_atual;
  const ativa = Boolean(dados.ativa);
  const cfg = dados.config || {};

  porId('op-pasta-saida').textContent = dados.pasta_saida || '—';
  preencherConfig(cfg);

  const resumo = rodada ? (rodada.resumo_estados || {}) : {};
  const total = rodada ? Number(rodada.total_tarefas || 0) : 0;
  const validados = Number(resumo.baixado_validado || 0);
  const ok = Number(resumo.em_dia_confirmado || 0) + Number(resumo.pago || 0) + Number(resumo.anexado || 0);
  const pend = Number(resumo.aguardando_anexo || 0)
    + Number(resumo.divergencia || 0)
    + Number(resumo.falha_consulta || 0)
    + Number(resumo.nao_localizado || 0)
    + Number(resumo.autenticacao_necessaria || 0);

  porId('op-kpi-total').textContent = String(total);
  porId('op-kpi-validados').textContent = String(validados);
  porId('op-kpi-ok').textContent = String(ok);
  porId('op-kpi-pendencias').textContent = String(pend);

  const badge = porId('op-badge-status');
  badge.classList.remove('estado-ok', 'estado-aviso', 'estado-erro');
  const statusRodada = rodada ? rodada.status : 'ocioso';
  badge.textContent = ativa ? 'Em execução' : (rodada ? statusRodada : 'Ocioso');
  badge.classList.add(classeBadgeStatus(ativa ? 'em_execucao' : statusRodada));

  const textoStatus = porId('op-resumo-status');
  if (ativa) {
    textoStatus.textContent = `Executando rodada ${rodada.id.slice(0, 8)} (${rodada.modo}) · lote atual: ${rodada.limite_lote}.`;
  } else if (rodada && rodada.motivo_pausa) {
    textoStatus.textContent = `Rodada pausada: ${rodada.motivo_pausa}`;
  } else if (rodada) {
    textoStatus.textContent = `Última rodada: ${rodada.id.slice(0, 8)} (${rodada.modo}) · status: ${rodada.status}.`;
  } else {
    textoStatus.textContent = 'Pronto para planejar em modo somente leitura antes de iniciar o piloto.';
  }

  const progWrap = porId('op-progresso-wrap');
  if (rodada && total > 0) {
    progWrap.hidden = false;
    const concl = Number(rodada.concluidas || 0);
    const pct = Math.min(100, Math.round((concl / total) * 100));
    porId('op-progresso-fill').style.width = `${pct}%`;
    porId('op-progresso-texto').textContent = `${concl} / ${total} (${pct}%)`;
  } else {
    progWrap.hidden = true;
  }

  porId('op-planejar').disabled = ativa;
  porId('op-iniciar-piloto').disabled = ativa;
  const btnAuto = porId('op-iniciar-auto');
  btnAuto.hidden = !cfg.piloto_aprovado;
  btnAuto.disabled = ativa;
  porId('op-pausar').hidden = !ativa;
  porId('op-retomar').hidden = ativa || !rodada || !['pausada', 'planejada'].includes(rodada.status);
  porId('op-cancelar').hidden = !ativa && (!rodada || !['pausada', 'planejada'].includes(rodada.status));

  const linkHtml = porId('op-baixar-html');
  const linkCsv = porId('op-baixar-csv');
  if (rodada) {
    linkHtml.hidden = false;
    linkCsv.hidden = false;
    linkHtml.href = `/api/operacao/rodadas/${rodada.id}/relatorio/html`;
    linkCsv.href = `/api/operacao/rodadas/${rodada.id}/relatorio/csv`;
    porId('op-meta-rodada').textContent =
      `Rodada ${rodada.id.slice(0, 12)} · Mês ${formatarMes(rodada.mes_referencia)} · ` +
      `Modo: ${rodada.modo} · Lote: ${rodada.limite_lote}`;
  } else {
    linkHtml.hidden = true;
    linkCsv.hidden = true;
  }

  renderizarTabela(rodada, dados.rotulos_estado);
  renderizarEventos(rodada ? rodada.eventos : []);
  renderizarHistorico(dados.historico || []);

  clearTimeout(timerPoll);
  if (ativa) {
    timerPoll = setTimeout(() => atualizarStatus().catch(() => {}), 2000);
  }
}

async function atualizarStatus() {
  const dados = await api('/api/operacao/status');
  aplicarStatus(dados);
}

async function carregarRodadaEspecifica(rodadaId) {
  try {
    const rodada = await api(`/api/operacao/rodadas/${rodadaId}`);
    if (estadoAtual) {
      aplicarStatus({...estadoAtual, rodada_atual: rodada});
    }
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
}

const inputMes = porId('op-mes');
if (inputMes) {
  const agora = new Date();
  inputMes.value = `${agora.getFullYear()}-${String(agora.getMonth() + 1).padStart(2, '0')}`;
}

porId('op-planejar').addEventListener('click', async () => {
  avisar('op-retorno', 'Executando planejamento somente leitura (sem abrir o portal)…');
  try {
    const rodada = await api('/api/operacao/planejar', 'POST', {
      mes: inputMes.value || null,
      modo: 'planejamento',
    });
    await atualizarStatus();
    avisar('op-retorno', `Planejamento concluído: ${rodada.total_tarefas} matrícula(s) conciliadas. Relatórios HTML/CSV prontos.`);
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
});

porId('op-iniciar-piloto').addEventListener('click', async () => {
  const confirmado = window.confirm(
    'Iniciar piloto real com até 3 matrículas?\n\n' +
    'O Superlógica será consultado somente para leitura e nenhum arquivo será anexado automaticamente.'
  );
  if (!confirmado) return;
  avisar('op-retorno', 'Iniciando piloto real controlado (até 3 matrículas)…');
  try {
    await api('/api/operacao/iniciar', 'POST', {
      modo: 'piloto',
      mes: inputMes.value || null,
    });
    await atualizarStatus();
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
});

porId('op-iniciar-auto').addEventListener('click', async () => {
  const confirmado = window.confirm(
    'Iniciar rodada completa da Operação Automática?\n\n' +
    'Você pode pausar ou cancelar com segurança a qualquer momento.'
  );
  if (!confirmado) return;
  avisar('op-retorno', 'Iniciando rodada completa…');
  try {
    await api('/api/operacao/iniciar', 'POST', {
      modo: 'automatico',
      mes: inputMes.value || null,
    });
    await atualizarStatus();
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
});

porId('op-pausar').addEventListener('click', async () => {
  try {
    await api('/api/operacao/pausar', 'POST');
    avisar('op-retorno', 'Pausando após concluir a matrícula atual…');
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
});

porId('op-retomar').addEventListener('click', async () => {
  const id = estadoAtual && estadoAtual.rodada_atual ? estadoAtual.rodada_atual.id : '';
  try {
    const qs = id ? `?rodada_id=${encodeURIComponent(id)}` : '';
    await api(`/api/operacao/retomar${qs}`, 'POST');
    avisar('op-retorno', 'Retomando rodada a partir do último checkpoint…');
    await atualizarStatus();
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
});

porId('op-cancelar').addEventListener('click', async () => {
  try {
    await api('/api/operacao/cancelar', 'POST');
    avisar('op-retorno', 'Cancelamento solicitado.');
    await atualizarStatus();
  } catch (erro) {
    avisar('op-retorno', erro.message, true);
  }
});

porId('op-abrir-pasta').addEventListener('click', async () => {
  try {
    await api('/api/configuracao/pasta/abrir', 'POST');
    avisar('op-backup-retorno', 'Pasta de faturas aberta no Windows Explorer.');
  } catch (erro) {
    avisar('op-backup-retorno', erro.message, true);
  }
});

porId('op-backup').addEventListener('click', async () => {
  try {
    const res = await api('/api/operacao/backup', 'POST');
    avisar('op-backup-retorno', `Backup portável salvo sem credenciais: ${res.nome}`);
  } catch (erro) {
    avisar('op-backup-retorno', erro.message, true);
  }
});

porId('cfg-piloto-aprovado').addEventListener('change', (ev) => {
  const chkAgend = porId('cfg-agendamento');
  chkAgend.disabled = !ev.target.checked;
  if (!ev.target.checked) chkAgend.checked = false;
});

porId('op-config-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const horarios = porId('cfg-horarios').value
    .split(',')
    .map((h) => h.trim())
    .filter(Boolean);
  try {
    const salva = await api('/api/operacao/config', 'PUT', {
      horarios,
      lote_inicial: Number(porId('cfg-lote-inicial').value),
      lote_max: Number(porId('cfg-lote-max').value),
      max_tentativas: Number(porId('cfg-tentativas').value),
      espera_base_seg: Number(porId('cfg-espera').value),
      piloto_aprovado: porId('cfg-piloto-aprovado').checked,
      agendamento_ativo: porId('cfg-agendamento').checked,
    });
    preencherConfig(salva);
    await atualizarStatus();
    avisar('cfg-retorno', 'Configuração salva.');
  } catch (erro) {
    avisar('cfg-retorno', erro.message, true);
  }
});

for (const btn of document.querySelectorAll('[data-op-filtro]')) {
  btn.addEventListener('click', () => {
    filtroEstado = btn.dataset.opFiltro || 'todos';
    for (const outro of document.querySelectorAll('[data-op-filtro]')) {
      outro.classList.toggle('ativo', outro === btn);
    }
    if (estadoAtual) {
      renderizarTabela(estadoAtual.rodada_atual, estadoAtual.rotulos_estado);
    }
  });
}

atualizarStatus().catch((erro) => avisar('op-retorno', erro.message, true));

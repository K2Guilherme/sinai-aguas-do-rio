const el = (id) => document.getElementById(`sl-${id}`);
const formCredenciais = el('form-credenciais');
const formConsulta = el('form-consulta');
const dataLocal = (dia) => [dia.getFullYear(), dia.getMonth() + 1, dia.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
const hoje = new Date();
const moeda = new Intl.NumberFormat('pt-BR', {style: 'currency', currency: 'BRL'});
const condominios = new Map();
let consulta = null;
let importando = false;
let timerImportacao;

el('inicio').value = dataLocal(new Date(hoje.getFullYear(), hoje.getMonth(), 1));
el('fim').value = dataLocal(new Date(hoje.getFullYear(), hoje.getMonth(), hoje.getDate() + 30));

async function fetchJson(url, metodo = 'GET', dados) {
  const resposta = await fetch(url, {
    method: metodo,
    headers: dados ? {'Content-Type': 'application/json'} : {},
    body: dados ? JSON.stringify(dados) : undefined,
  });
  if (resposta.status === 204) return null;
  const retorno = await resposta.json();
  if (!resposta.ok) {
    throw new Error(typeof retorno.detail === 'string' ? retorno.detail : 'Confira os dados informados e tente novamente.');
  }
  return retorno;
}

function requisitar(rota, dados) {
  return fetchJson(`/api/superlogica/${rota}`, dados ? 'POST' : 'GET', dados);
}

function aviso(id, texto, erro = false) {
  const recipiente = el(id);
  recipiente.textContent = texto;
  recipiente.hidden = !texto;
  recipiente.classList.toggle('erro', erro);
}

function conexaoAberta(aberta) {
  el('credenciais').hidden = !aberta;
  el('conectar').setAttribute('aria-expanded', String(aberta));
  if (aberta) formCredenciais.elements.app_token.focus();
}

function mostrarMatriculas(matriculasConsultadas = []) {
  const escolhido = condominios.get(el('condominio').value);
  el('vinculo').hidden = !escolhido;
  if (!escolhido) return;
  const daApi = [...new Set([...escolhido.matriculas, ...matriculasConsultadas])];
  const locais = escolhido.matriculas_locais.filter((m) => !daApi.includes(m));
  const linhas = [];
  if (daApi.length) linhas.push(`Superlógica: ${daApi.join(', ')}`);
  if (locais.length) linhas.push(`Cadastro local: ${locais.join(', ')}`);
  el('matriculas').textContent = linhas.join(' · ') || 'Nenhuma matrícula identificada nos dados recebidos ou no cadastro local.';
}

function atualizarEstadoImportacao(ativo) {
  importando = ativo;
  el('importar').disabled = ativo || !el('condominio').value;
  el('condominio').disabled = ativo || condominios.size === 0;
}

function mostrarCondominios(dados) {
  condominios.clear();
  el('condominio').replaceChildren(new Option('Selecione um condomínio', ''));
  const contagens = new Map();
  const chaveNome = (nome) => String(nome || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  for (const item of dados) {
    const chave = chaveNome(item.nome);
    contagens.set(chave, (contagens.get(chave) || 0) + 1);
  }
  for (const item of dados) {
    condominios.set(item.id, item);
    const duplicado = (contagens.get(chaveNome(item.nome)) || 0) > 1;
    el('condominio').append(new Option(duplicado ? `${item.nome} (ID ${item.id})` : item.nome, item.id));
  }
  atualizarEstadoImportacao(importando);
  el('conectar').textContent = 'Trocar tokens';
  if (el('desconectar')) el('desconectar').hidden = false;
  el('status').textContent = dados.length ? `Conectado · ${dados.length} ${dados.length === 1 ? 'condomínio acessível' : 'condomínios acessíveis'}` : 'Conectado · nenhum condomínio disponível para estes tokens.';
}

function limparResultados() {
  consulta = null;
  el('linhas').replaceChildren();
  el('tabela').hidden = true;
  el('paginacao').hidden = true;
  aviso('retorno', '');
  if (!importando) {
    aviso('importar-retorno', '');
    el('ir-captura').hidden = true;
  }
  mostrarMatriculas();
  el('buscar').disabled = !el('condominio').value;
  atualizarEstadoImportacao(importando);
}

function dataBr(data) {
  return data ? data.split('-').reverse().join('/') : '—';
}

function valorBr(valor) {
  if (valor === null || valor === '') return '—';
  const numero = Number(valor.includes(',') ? valor.replace(/\./g, '').replace(',', '.') : valor);
  return Number.isFinite(numero) ? moeda.format(numero) : valor;
}

function situacaoLiquidada(item) {
  if (item.liquidada) return true;
  if (item.liquidada === false) return false;
  const normalizada = String(item.situacao || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase();
  return /liquid|pag|baix/.test(normalizada) && !/\b(?:a\s+pagar|nao\s+liquid|cancel|estorn|abert|pendent)/.test(normalizada);
}

function preencherDespesas(dados) {
  el('linhas').replaceChildren();
  for (const item of dados.despesas) {
    const linha = document.createElement('tr');
    if (item.eh_agua) linha.className = 'linha-agua';
    const colunas = [
      item.descricao || (item.id ? `Despesa #${item.id}` : '—'),
      item.favorecido || '—',
      dataBr(item.competencia),
      dataBr(item.vencimento),
      valorBr(item.valor),
      item.situacao || '—',
      item.matriculas.join(', ') || '—',
    ];
    colunas.forEach((texto, indice) => {
      const celula = document.createElement('td');
      if (indice === 5) {
        const pill = document.createElement('span');
        pill.className = `pill-status ${situacaoLiquidada(item) ? 'pill-salvo' : 'pill-neutro'}`;
        pill.textContent = texto;
        celula.append(pill);
        if (item.tem_anexo !== null && item.tem_anexo !== undefined) {
          const seloAnexo = document.createElement('span');
          seloAnexo.className = `selo-anexo ${item.tem_anexo ? 'selo-com-anexo' : 'selo-sem-anexo'}`;
          seloAnexo.textContent = item.tem_anexo ? 'Com anexo' : 'Sem anexo';
          celula.append(seloAnexo);
        }
      } else {
        celula.textContent = texto;
        if (indice === 0 && item.eh_agua) {
          const selo = document.createElement('span');
          selo.className = 'selo-agua';
          selo.textContent = 'Água';
          celula.append(selo);
        }
      }
      linha.append(celula);
    });
    el('linhas').append(linha);
  }
  mostrarMatriculas(dados.despesas.flatMap(({matriculas}) => matriculas));
  el('tabela').hidden = dados.despesas.length === 0;
  el('paginacao').hidden = dados.pagina === 1 && !dados.tem_proxima;
  el('anterior').disabled = dados.pagina <= 1;
  el('proxima').disabled = !dados.tem_proxima;
  el('pagina').textContent = `Página ${dados.pagina}`;
  aviso('retorno', dados.despesas.length ? `${dados.despesas.length} ${dados.despesas.length === 1 ? 'despesa nesta página' : 'despesas nesta página'}.` : 'Nenhuma despesa retornada neste período para esta página.');
}

async function pesquisar(pagina) {
  const condominio = el('condominio').value;
  const inicio = el('inicio').value;
  const fim = el('fim').value;
  if (!condominio || !inicio || !fim) return;
  if (fim < inicio) {
    aviso('retorno', 'A data final deve ser igual ou posterior à data inicial.', true);
    return;
  }
  const filtros = [el('condominio'), el('inicio'), el('fim'), el('buscar')];
  for (const filtro of filtros) filtro.disabled = true;
  el('conectar').disabled = true;
  const botaoCredenciais = formCredenciais.querySelector('button');
  botaoCredenciais.disabled = true;
  el('anterior').disabled = true;
  el('proxima').disabled = true;
  aviso('retorno', 'Consultando despesas no Superlógica…');
  try {
    const qs = new URLSearchParams({condominio, inicio, fim, pagina});
    const dados = await requisitar(`despesas?${qs}`);
    preencherDespesas(dados);
    consulta = dados;
  } catch (erro) {
    aviso('retorno', erro.message, true);
    if (consulta) {
      el('anterior').disabled = consulta.pagina <= 1;
      el('proxima').disabled = !consulta.tem_proxima;
    }
  } finally {
    for (const filtro of filtros) filtro.disabled = false;
    atualizarEstadoImportacao(importando);
    el('conectar').disabled = false;
    botaoCredenciais.disabled = false;
  }
}

async function atualizarVinculosCondominios() {
  const atualizado = await requisitar('condominios');
  for (const item of atualizado) {
    condominios.set(item.id, item);
  }
  mostrarMatriculas(consulta ? consulta.despesas.flatMap(({matriculas}) => matriculas) : []);
}

async function acompanharImportacao() {
  clearTimeout(timerImportacao);
  const estado = await fetchJson('/api/matriculas/sincronizacao');
  if (!estado) {
    atualizarEstadoImportacao(false);
    return;
  }
  if (estado.ativo) {
    atualizarEstadoImportacao(true);
    const etapa = estado.total > 1 ? ` (${estado.indice}/${estado.total})` : '';
    const pagina = estado.pagina ? ` · página ${estado.pagina}` : '';
    aviso('importar-retorno', `Consultando ${estado.condominio}${etapa}${pagina}…`);
    timerImportacao = setTimeout(() => acompanharImportacao().catch(() => {
      aviso('importar-retorno', 'A conexão local caiu. Recarregue a tela para acompanhar a importação.', true);
      atualizarEstadoImportacao(false);
    }), 1600);
    return;
  }
  atualizarEstadoImportacao(false);
  if (estado.erro) {
    aviso('importar-retorno', estado.erro, true);
    return;
  }
  if (!estado.resultado) return;
  const {inseridas, existentes, conflitos = []} = estado.resultado;
  const falhas = Array.isArray(estado.falhas) ? estado.falhas : [];
  const diag = Array.isArray(estado.diagnostico_agua) ? estado.diagnostico_agua : [];
  const pendencias = conflitos.length + falhas.length;
  let mensagem;
  if (inseridas === 0 && existentes === 0 && pendencias === 0 && diag.length === 0) {
    mensagem = 'Nenhuma matrícula de água foi identificada no cadastro ou nas despesas desse período.';
  } else {
    const partes = [`${inseridas} importadas`, `${existentes} já cadastradas`, `${pendencias} pendências`];
    if (diag.length > 0) {
      const semMat = diag.reduce((total, item) => total + (item.despesas || 0), 0);
      partes.push(`${semMat} ${semMat === 1 ? 'despesa de água sem matrícula' : 'despesas de água sem matrícula'}`);
    }
    mensagem = `${partes.join(' · ')}.`;
  }
  aviso('importar-retorno', mensagem);
  el('ir-captura').hidden = false;
  await atualizarVinculosCondominios().catch(() => {});
}

el('importar').addEventListener('click', async () => {
  const condominio = el('condominio').value;
  const inicio = el('inicio').value;
  const fim = el('fim').value;
  if (!condominio || !inicio || !fim || importando) return;
  if (fim < inicio) {
    aviso('importar-retorno', 'A data final deve ser igual ou posterior à data inicial.', true);
    return;
  }
  atualizarEstadoImportacao(true);
  el('ir-captura').hidden = true;
  aviso('importar-retorno', 'Iniciando importação de matrículas…');
  try {
    await fetchJson('/api/matriculas/sincronizar', 'POST', {condominio: Number(condominio), inicio, fim});
    await acompanharImportacao();
  } catch (erro) {
    aviso('importar-retorno', erro.message, true);
    atualizarEstadoImportacao(false);
  }
});

el('conectar').addEventListener('click', () => conexaoAberta(el('credenciais').hidden));
if (el('desconectar')) {
  el('desconectar').addEventListener('click', async () => {
    if (!window.confirm('Desconectar a conta do Superlógica e apagar os tokens salvos deste computador?')) return;
    el('desconectar').disabled = true;
    try {
      await requisitar('desconectar', {});
      condominios.clear();
      el('condominio').replaceChildren(new Option('Selecione um condomínio', ''));
      el('desconectar').hidden = true;
      el('conectar').textContent = 'Conectar Superlógica';
      el('status').textContent = 'Desconectado. Informe os tokens para reconectar.';
      limparResultados();
    } catch (erro) {
      aviso('retorno', erro.message, true);
    } finally {
      el('desconectar').disabled = false;
    }
  });
}
formCredenciais.addEventListener('submit', async (evento) => {
  evento.preventDefault();
  const botao = formCredenciais.querySelector('button');
  botao.disabled = true;
  el('buscar').disabled = true;
  el('anterior').disabled = true;
  el('proxima').disabled = true;
  aviso('cred-retorno', 'Validando os tokens com o Superlógica…');
  try {
    const dados = await requisitar('conectar', Object.fromEntries(new FormData(formCredenciais)));
    formCredenciais.reset();
    aviso('cred-retorno', '');
    mostrarCondominios(dados);
    limparResultados();
    conexaoAberta(false);
    (dados.length ? el('condominio') : el('conectar')).focus();
  } catch (erro) {
    aviso('cred-retorno', erro.message, true);
    el('buscar').disabled = !el('condominio').value;
    if (consulta) {
      el('anterior').disabled = consulta.pagina <= 1;
      el('proxima').disabled = !consulta.tem_proxima;
    }
  } finally {
    botao.disabled = false;
  }
});

for (const id of ['condominio', 'inicio', 'fim']) el(id).addEventListener('change', limparResultados);
formConsulta.addEventListener('submit', (evento) => { evento.preventDefault(); pesquisar(1); });
el('anterior').addEventListener('click', () => pesquisar(consulta.pagina - 1));
el('proxima').addEventListener('click', () => pesquisar(consulta.pagina + 1));

requisitar('status').then(async ({configurado}) => {
  if (!configurado) {
    el('status').textContent = 'Aguardando os tokens da sua conta.';
    return;
  }
  mostrarCondominios(await requisitar('condominios'));
}).catch((erro) => { el('status').textContent = erro.message; });

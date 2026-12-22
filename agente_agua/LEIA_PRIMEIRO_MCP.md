# Bob Água — ponte MCP privada v0.3
## 1. Instalar sem mexer no programa em execução
**Novidade v0.3:** agora você pode extrair o ZIP em Downloads (ou outra pasta temporária) e executar **INSTALAR_BOB_AGUA.cmd** na raiz do ZIP extraído. O instalador encontra a pasta do projeto, solicita confirmação e copia apenas os arquivos do Bob Água. Se não encontrar, cole o caminho da pasta do projeto original. Não execute diretamente dentro do ZIP.
1. Mantenha o Sinai Connect rodando na porta local 8765.
2. Execute **INSTALAR_BOB_AGUA.cmd** (ou **05_INSTALAR_MCP.cmd** dentro de agente_agua).
3. Confirme o projeto correto: `C:\Users\guilherme.paiva\Pictures\Projeto fatura AGUA`. O instalador cria seu ambiente Python independente, testa 30 casos fictícios, valida a comunicação MCP, consulta o estado do projeto e preserva configurações, histórico e relatórios.
4. Ao final, use a pasta **agente_agua** que está dentro do projeto real, não a cópia temporária de Downloads. Verifique `sinai_connect: online` e `superlogica_configurado: true`. Se necessário, faça login no portal como de costume. Não compartilhe segredos.

O instalador utiliza o Python já disponível (do projeto, launcher py ou PATH) para criar o ambiente isolado. O ambiente original não precisa estar dentro do projeto nem ser alterado. Se não encontrar nenhum Python, instale ou localize a instalação oficial aprovada pelo seu ambiente de trabalho. A pasta do projeto é validada pela presença de iniciar.py, sinai/faturas.py e sinai/web.py. Não rode 04_AUTOMATICO simultaneamente ao MCP.

## 2. Conectar usando somente o túnel oficial
Acesso a partir da nuvem requer associação com o workspace **Sinai** e uma organização OpenAI Platform autorizada. O script não abre uma porta para a Internet e não usa VPS, proxy público ou compartilhamento de pasta.

- Abra https://platform.openai.com/settings/organization/tunnels. Crie (ou escolha) um túnel privado chamado Bob Água Sinai; associe à organização Platform e ao workspace Sinai. Se não tiver Tunnels Read + Manage, peça ao administrador.
- Na mesma plataforma, crie uma chave **de execução** restrita (Tunnels Read + Use), não uma chave de administrador: https://platform.openai.com/settings/organization/api-keys. Não cole a chave no ChatGPT. A disponibilidade e eventuais custos/limites dependem da organização; a assinatura ChatGPT não substitui a chave de Platform.
- Baixe o cliente Windows oficial (arquitetura do seu PC) de https://github.com/openai/tunnel-client/releases/latest ou do botão de download da página de túneis. Extraia o executável `tunnel-client.exe` na pasta `agente_agua` ou instale no PATH. Respeite os controles de segurança do Windows/empresa; não desative proteção.
- Execute **06_CONECTAR_TUNEL.cmd**. Escolha 1 na primeira vez, informe o Tunnel ID completo (não é a chave), depois a chave de execução no prompt protegido. O script faz `init`, `doctor --explain` e `run`. O cliente precisa ficar aberto enquanto o agente utiliza o MCP. Opção 2 retoma perfil já configurado. A chave fica no ambiente do subprocesso, não no ZIP/configuração/linha de comando.
- Na página Agentes do ChatGPT, abra **Bob Água — Sinai Connect**; em Explorar aplicativos, Adicionar servidor MCP personalizado (ou Plugins > +), selecione conexão **Tunnel**, escolha o túnel e configure a autenticação conforme a política da organização. Use plugin privado, sem compartilhamento amplo. O túnel e o workspace controlam o acesso; o servidor stdio não oferece OAuth independente. Se sua organização exigir OAuth ou autenticação adicional, não prossiga sem configurar isso. O cliente precisa estar saudável para descobrir as sete ferramentas.
- Se o túnel não aparecer, confira associação e permissões em Platform/ChatGPT. O túnel oficial precisa de HTTPS de saída para api.openai.com:443.

Documentação oficial: https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
Onboarding: https://github.com/openai/tunnel-client/blob/master/docs/onboarding.md

## 3. Primeiro teste no agente
Envie: "Use verificar_conexao. Diga se a ponte e o Sinai Connect estão online. Não inicie capturas."
Depois: "Liste os primeiros condomínios e planeje dezembro de 2026 por vencimento para um único condomínio. Consulte a operação pelo ID e resuma os resultados. Não capture." (Escolha outro mês se desejado.)
O planejamento consulta apenas o ERP; o resultado detalhado fica em agente_agua\saida\AAAA-MM\PLANO.html.

Depois de validar o plano, execute **07_LIBERAR_PILOTO.cmd**, digite PILOTO, e solicite ao Bob: "Inicie captura de 1 matrícula do plano confirmado; acompanhe e resuma as pendências. Não anexe ao Superlógica." O agente pode iniciar até 3 matrículas por operação piloto (não é limite diário); desabilite o piloto após validar via **08_BLOQUEAR_CAPTURAS.cmd**. 
Os PDFs originais validados ficam em agente_agua\saida\AAAA-MM\PARA_ANEXAR. O relatório mensal fica em RELATORIO.html e cada operação conserva sua própria cópia do relatório em mcp_jobs\ID.
Não confunda relatório concluído com todas as contas prontas. Conferir valor e correspondência antes do anexo manual. "Sem PDF" não é quitação.

## 4. Operação e autonomia
- O agente usa sete ferramentas com parâmetros delimitados. Não recebe tokens, CNPJs, valores, conteúdo integral de PDFs, caminhos absolutos ou permissões de terminal/SQL.
- O supervisor local valida emissor, matrícula, vencimento e competência quando conhecida, gere deduplicação, intervalos de tentativa, ajuste de lote e memória. Ele não altera seu código automaticamente.
- Um plano completo e recente (menos de 24h) precede cada captura. O executor refaz a consulta antes de baixar. Solicitações usam identificadores idempotentes. Sem respostas definitivas, não repete POST automaticamente.
- Para liberar ciclo completo futuramente (só após piloto conferido), abra CMD nesta pasta e rode `.venv-mcp\Scripts\python.exe mcp_local.py liberar-completo`, digite COMPLETO. A permissão é separada do piloto; bloquear-capturas revoga ambas para novas operações, não cancela buscas iniciadas. A sincronização de vínculos fica desabilitada na ponte por padrão para evitar mudanças de cadastro local. Só habilite se já validada.
- Agendamento futuro: crie automação no Bob Água (filtro de competência/vencimento conforme a regra operacional) quando o teste real estiver aprovado; o PC precisa ligado, cliente ativo, portal com login válido. Até lá, nenhum agendamento automático é instalado. O script local anterior também possui modo automático; não use ambos simultaneamente.
- Para transportar a outro Windows: copie o projeto e os dados necessários pelos meios corporativos autorizados; reinstale dependências e cliente do túnel; refaça o perfil com o novo caminho. Não deixe os dois clientes/executores ativos ao mesmo tempo.
- Operação pendente após queda do computador: não apague o journal. Confira o painel, aguarde ou encerre o executor que bloqueou, e use `.venv-mcp\Scripts\python.exe mcp_local.py reconciliar --operacao ID` somente após confirmar ausência de busca ativa. Isso preserva o checkpoint original. Caso o supervisor tenha uma captura de identificação desconhecida, siga a reconciliação manual descrita em README.md.

## Instruções adicionais para o agente
Veja INSTRUCOES_AGENTE_MCP.txt. Não execute fluxo real sem permissões do PC e plano completo. 
## Validação realizada
30 testes unitários com dados sintéticos, dos quais 12 específicos da ponte, mais 1 teste de transporte com SDK MCP real (inicialização 2025-11-25, descoberta das ferramentas, chamada e recusa de argumentos inválidos). O ambiente Windows, a autenticação do túnel e a API ativa do usuário ainda precisam ser validados no PC. 

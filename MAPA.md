# Mapa do Sinai Connect

## Entrega desta fase

Uma tela local para cadastrar condomínios e matrículas da Águas do Rio. Você seleciona as matrículas e inicia a busca. O Sinai Connect usa uma sessão autorizada, consulta as contas, baixa os PDFs originais por HTTPS, confere a matrícula de cada documento e salva cada fatura com o nome do condomínio correspondente.

```mermaid
flowchart LR
    A[Cadastrar condomínio e matrícula] --> B[Selecionar matrículas e iniciar busca]
    B --> C{Sessão autorizada ativa?}
    C -- Não --> D[Usuário faz login uma vez no portal]
    D --> C
    C -- Sim --> E[Sinai Connect consulta as matrículas]
    E --> F[Baixa os PDFs originais por HTTPS]
    F --> G{PDF íntegro e resposta vinculada à matrícula selecionada?}
    G -- Sim --> H[Salva com o nome do condomínio]
    G -- Não ou incerto --> I[Mostra a pendência para conferência]
```

## Etapas e evidências

| Ordem | Entrega | Estado |
| --- | --- | --- |
| 1 | Tela local com cadastro, seleção de matrículas e acionamento da busca | Implementada. Cadastro persistente em SQLite (`dados/sinai.sqlite3` em modo WAL com `matriculas`, `vinculos_superlogica`, `ultima_captura`, `condominios`, `historico_faturas` e `configuracoes`), sincronização em lote do Superlógica (`Todos os condomínios` ou individual) com persistência segura de tokens via Windows DPAPI (`sinai/seguranca.py`), configuração/abertura da pasta raiz no Explorer, controle de ciclo mensal (**Resetar ciclo**) e cancelamento de busca. |
| 2 | Confirmar o fluxo autorizado de autenticação, consulta e download por HTTPS | Download confirmado no portal autenticado, com resposta HTTP 200 em JSON. Falta validar como o Sinai Connect terá uma sessão própria autorizada diretamente pelo backend sem navegador. |
| 3 | Busca automática sequencial com a mesma sessão | Captura em segundo plano implementada via sessão dedicada do Edge com Playwright (`sinai/sessao_portal.py`), com botões **Abrir portal**, **Minimizar portal** e **Fechar portal** na tela (mantendo login manual pelo usuário e fallback `portal-edge.ps1`). Inclui janela de 3 meses (mês anterior, atual e próximo) lendo os cards reais (`<dia> DE <MÊS>`, `MÊS/AA` como `DEZEMBRO/26`, `Vencimento: DD/MM/AAAA`, `EMITIR 2ª VIA`), múltiplos downloads por matrícula, fechamento automático de overlays (`Selecione uma matrícula`, `Evite emitir 2ª via`, `MANUTENÇÃO EMERGENCIAL`), espera de carregamento, retentativa automática (1x), log por etapa em `dados/captura.log` e conferência visual opcional com Gemini (`sinai/ia_fallback.py`). |
| 4 | Validação do PDF, faturas em dia e salvamento por condomínio | Implementada e coberta por 85 testes automatizados (`tests/`). PDFs são conferidos por concessionária, matrícula e período (`REFERÊNCIA` ou `VENCIMENTO`) e salvos em `<pasta raiz>/<Condomínio>/CONDOMÍNIO - REF MM-AAAA - VENC DD-MM-AAAA - MATRÍCULA.pdf` (com sufixo `(2)` em colisão distinta). Faturas vencidas (`faturas_vencidas`) são registradas no SQLite e destacadas no painel; matrículas sem faturas em aberto/no período geram `CONDOMÍNIO - MM-AAAA - MATRÍCULA - EM DIA.txt` com link de download e motivo detalhado na tela. |
| 5 | Provar o fluxo completo com duas matrículas autorizadas | Pendente validação real ponta a ponta na interface (`http://127.0.0.1:8765`) conectando tokens reais do Superlógica, escolhendo a pasta de destino, minimizando o portal autenticado e rodando um lote com matrícula em dia + matrícula com fatura. |

## Critério de aceite

- Cadastrar duas matrículas na tela, cada uma com seu condomínio.
- Selecionar as duas e acionar uma única busca.
- Se necessário, fazer um único login diretamente no portal da concessionária. A senha é digitada no portal.
- O Sinai Connect consulta as duas matrículas e obtém pelo menos um PDF original de cada via HTTPS, sem exigir troca de matrícula ou clique de download pelo usuário.
- Os dois arquivos saem com o condomínio correto. Em caso de divergência de matrícula, falha de sessão ou de download, a interface indica o ocorrido e evita registrar um sucesso incorreto.

## Fluxo HTTPS observado no portal

1. O usuário entra na Agência Virtual e escolhe uma matrícula autorizada. O portal consulta as faturas vinculadas a ela.
2. Ao solicitar a segunda via, o portal envia um `GET` HTTPS a `api.aegea.com.br`, na operação `fatura/segunda-via/download`. A requisição observada inclui matrícula, zona de ligação, número do aviso, ano e mês de lançamento. Esses dados da fatura complementam a matrícula cadastrada no Sinai Connect.
3. O servidor retornou HTTP 200 com `Content-Type: application/json`. O código público do portal usa os campos `content.bytes` e `content.nome` para baixar o PDF. O PDF que o usuário baixou coincidiu com a matrícula e a competência da requisição observada.
4. Na futura captura automática, o Sinai Connect deverá escolher o nome do condomínio pela matrícula usada na consulta e confirmar a integridade do PDF antes de salvar. A leitura do texto do documento é uma conferência adicional. OCR fica reservado a documentos sem texto quando houver necessidade de conferir campos. Uma fatura obtida de outra matrícula fica fora desse vínculo.

Quando o portal confirmar que não há faturas em aberto (ou apenas faturas fora da janela de 3 meses: mês anterior, atual e próximo), a fila registra esse resultado no cadastro local, gera um comprovante `CONDOMÍNIO - MM-AAAA - MATRÍCULA - EM DIA.txt` na pasta do condomínio e segue para a próxima matrícula. Falhas de acesso ou dúvidas na identificação ficam como pendência. O fluxo principal usa regras determinísticas de automação e leitura de PDF, com suporte opcional de fallback com Google Gemini (`sinai/ia_fallback.py`, chave salva com Windows DPAPI via `/api/configuracao/ia`) acionado apenas quando um popup ou banner desconhecido trava a tela.

Cada PDF válido é guardado na pasta do respectivo condomínio dentro da pasta raiz configurada na interface (padrão `dados/faturas`). O nome do arquivo segue `CONDOMÍNIO - MM-AAAA - MATRÍCULA.pdf` (com sufixo incremental `(2)` em caso de arquivo distinto no mesmo mês). O conteúdo original da fatura é preservado.

## Limites do escopo

Esta fase atende apenas a Águas do Rio e roda localmente. Superlógica, anexação automática, conciliação financeira, outras concessionárias e implantação em produção ficam para fases posteriores. A autorização de acesso e os mecanismos de segurança da concessionária são respeitados em todas as etapas.

Na fase de Superlógica, a consulta usa a API somente para listar condomínios e despesas. Na aba **Captura de faturas**, a operação escolhe um condomínio da lista e sincroniza só as matrículas de água identificadas nele. A busca nas despesas usa o período informado. Conflitos ficam pendentes sem sobrescrever vínculos locais. A anexação de documentos fica para uma etapa posterior.

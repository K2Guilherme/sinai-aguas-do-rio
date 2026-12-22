# Sinai Connect

Projeto local para recuperar os PDFs originais da Águas do Rio e salvar cada fatura com o nome do condomínio correspondente. A prioridade é consultar várias matrículas autorizadas pela mesma sessão, por HTTPS.

O [mapa do projeto](MAPA.md) define o fluxo, o escopo e os critérios de aceite.

## Interface local

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m sinai abrir
```

Abra `http://127.0.0.1:8765` para cadastrar condomínios e matrículas. O cadastro local é salvo em `dados/sinai.sqlite3`.

## Consulta do Superlógica

Abra `http://127.0.0.1:8765/superlogica` e use **Conectar Superlógica** para testar o App Token e o Access Token emitidos no ERP. Os tokens informados pela interface ficam na memória do servidor até ele ser reiniciado. Para um ambiente que já injeta segredos no processo, também são aceitas as variáveis `SUPERLOGICA_APP_TOKEN` e `SUPERLOGICA_ACCESS_TOKEN`.

Selecione um condomínio e período. A consulta traz as despesas por data de vencimento, em todos os status e categorias, com até 50 itens por página. A tela identifica os campos de matrícula de água quando retornados de forma reconhecível pela API e mostra separadamente os vínculos do cadastro local quando o nome do condomínio coincide de forma inequívoca. A integração só faz consultas no Superlógica.

[Documentação da API Condomínios](https://apicondominios.superlogica.com/) · [Dados de consumo nas despesas](https://condominios.superlogica.com/hc/pt-br/articles/28274314733207-Como-cadastrar-informa%C3%A7%C3%B5es-de-consumo-em-despesas)

Na aba **Captura de faturas**, escolha um condomínio na lista e clique em **Sincronizar matrículas**. O sistema consulta só o cadastro e as despesas do condomínio selecionado, no período de vencimento informado. Os vínculos de água identificados são importados para o banco local, e conflitos ficam pendentes. As matrículas importadas aparecem com a origem **Superlógica** e podem ser selecionadas para captura.

Por padrão, o fim do período de consulta fica 30 dias à frente para incluir despesas que já foram lançadas e ainda vão vencer. A captura pode baixar faturas ainda não vencidas quando a Águas do Rio já as disponibilizou no portal.

**Buscar faturas** inicia a captura experimental na Agência Virtual em uma aba já autenticada do Edge. O Sinai Connect localiza a matrícula e tenta baixar a primeira segunda via disponível, uma matrícula por vez. O progresso e os resultados aparecem na tela. O portal faz suas próprias requisições HTTPS pela sessão do navegador. A captura HTTPS direta pelo backend ainda aguarda uma forma autorizada de autenticação.

No teste atual, mantenha a Agência Virtual em primeiro plano durante a troca de matrícula. A execução em segundo plano será validada separadamente. A coluna **Última busca** registra `PDF salvo`, `Sem faturas em aberto` ou `Pendente`. A fila continua para a próxima matrícula após cada resultado.

Os downloads confirmados vão para `dados/faturas/<condomínio>/`. O nome segue `CONDOMÍNIO - AAAA-MM - MATRÍCULA - HASH.pdf`, com a referência extraída da fatura, sem alterar o PDF. Se a referência não puder ser confirmada, o nome indica isso. Se o Edge usa outra pasta, configure `SINAI_DOWNLOADS` ao iniciar o servidor.

## Situação da integração

- A Agência Virtual disponibiliza acesso para imobiliárias. A consulta rápida da página pública é voltada a faturas abertas ou atrasadas. O acesso autenticado é o fluxo escolhido para este projeto.
- A inspeção dos recursos públicos do portal identificou tráfego direcionado ao domínio `api.aegea.com.br` e referências a reCAPTCHA. Ainda não foi confirmada uma API documentada para captura automatizada, nem o contrato das operações autenticadas. A página pública sozinha não comprova que a recuperação direta é viável.
- A prova de conceito pendente consiste em observar o login e o fluxo de consulta na mesma sessão, trocar entre duas matrículas autorizadas e confirmar como os dois PDFs são entregues. A automação só avança com um meio autorizado e sem contornar verificações do portal.

Referências públicas: [Agência Virtual](https://servicosonline.aguasdorio.com.br/entrar) e [termos de uso da AEGEA](https://www.aguasdorio.com.br/termos-gerais-de-uso-de-sites-e-aplicativos-da-aegea/).

## Diagnóstico local

Execute no PowerShell, a partir da pasta do projeto:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-diagnostico.txt
.\.venv\Scripts\python.exe -m sinai diagnosticar
```

O diagnóstico abre uma sessão temporária no Microsoft Edge. Faça login diretamente na página da concessionária, consulte uma matrícula, acione o download, troque para uma segunda matrícula e repita. Feche a janela para encerrar. O relatório em `dados/diagnostico` contém horários, métodos, status, tipos de resposta e rotas redigidas. Senhas, cookies, tokens, parâmetros de URL, corpos e nomes dos downloads ficam fora desse relatório. O Playwright é usado apenas nesta investigação.

Para observar somente o login e a listagem inicial, execute `.\.venv\Scripts\python.exe -m sinai diagnosticar --somente-login`. Nesse modo, o próprio diagnóstico abre a página de segunda via quando observa uma requisição autenticada. Ele usa uma sessão de teste e não se conecta a janelas que já estavam abertas no perfil pessoal.

## Validar a organização de um PDF já baixado

```powershell
.\.venv\Scripts\python.exe -m sinai organizar 'C:\caminho\fatura.pdf' --condominio 'Nome do condomínio' --matricula '123456789'
```

O comando preserva os bytes originais e usa a mesma pasta por condomínio e o mesmo nome do fluxo automático. O mesmo arquivo com a mesma associação reaproveita o caminho de saída. PDFs com divergência ou sem campos reconhecíveis precisam de conferência manual.

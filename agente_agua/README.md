# Bob Água – agente supervisor local v0.1

Módulo adicional para o **Sinai Connect / Projeto fatura AGUA**. Não substitui, reinicia nem modifica o código-fonte do coletor. O agente aciona a API local em `127.0.0.1:8765`; o próprio Sinai Connect usa as suas sessões do Edge e a integração de leitura do Superlógica.

## Instalar e testar no Windows

1. Extraia a pasta `agente_agua` dentro de `C:\Users\guilherme.paiva\Pictures\Projeto fatura AGUA`. A estrutura deve ser:
   
   ```
   Projeto fatura AGUA/
     .venv/
     sinai/
     dados/
     iniciar.cmd
     agente_agua/
       01_TESTAR.cmd
       02_PLANEJAR.cmd
       03_TESTE_REAL.cmd
       04_AUTOMATICO.cmd
       agente.py
       config.json
   ```
   
2. Execute **01_TESTAR.cmd**. São testes offline usando a mesma leitura de PDF do projeto e uma API simulada, com dados fictícios. O exemplo é salvo em `demonstracao`. Nenhum acesso ao portal real.
3. Com o Sinai Connect aberto, execute **02_PLANEJAR.cmd**. Só consulta; não inicia capturas. Consulte `saida\AAAA-MM\PLANO.html` e CSV.
4. Quando a busca manual em andamento tiver terminado, execute **03_TESTE_REAL.cmd**. Captura no máximo três matrículas elegíveis; aguarde o relatório. O agente pode abrir o Edge dedicado se necessário (login manual). Não fecha seu navegador, não cancela a busca atual nem altera despesas.
5. **04_AUTOMATICO.cmd** ativa a execução completa repetida a cada 60 minutos, enquanto o processo estiver aberto e o Windows estiver ligado. Só utilize depois de validar o piloto real. O mês padrão é o mês corrente de vencimento; pode fixar o mês com `--mes AAAA-MM`. Não cria tarefas agendadas nem inicialização automática do Windows.

### Comandos opcionais PowerShell (dentro do projeto)

```powershell
.\.venv\Scripts\python.exe .\agente_agua\agente.py planejar --mes 2026-12
.\.venv\Scripts\python.exe .\agente_agua\agente.py rodar --mes 2026-12 --limite 3
.\.venv\Scripts\python.exe .\agente_agua\agente.py rodar --condominio 123 --limite 1
.\.venv\Scripts\python.exe .\agente_agua\agente.py automatico --todos
```

Use ID de condomínio real apenas se souber o ID do Superlógica. Não use duas instâncias do agente ao mesmo tempo. Se uma busca externa estiver ativa, o agente pausa e não a interrompe.

## Entrega

```
agente_agua/saida/
  estado.json               histórico, checkpoint, aprendizado operacional
  AAAA-MM/
    PARA_ANEXAR/
      Nome do condomínio [ID]/
        REF AAAA-MM - VENC AAAA-MM-DD - MAT matricula - DESP id.pdf
    ARQUIVADOS/             cópias próprias quando a API confirma o anexo
    REVISAR/                cópias próprias quando o plano deixa de confirmá-las
    RELATORIO.html
    RELATORIO.csv
    PLANO.html
    PLANO.csv
```

Valide o valor e a correspondência da despesa antes de anexar manualmente. O documento original é preservado, sem edição. O agente **não anexa no Superlógica**, não paga contas, não executa reset de ciclo, não muda destinos da captura original, não apaga arquivos do projeto. A pasta de saída do coletor existente continua como estava. O relatório é por despesa (não por condomínio). A pasta do agente contém cópias, úteis para anexação manual.

A seleção é por **vencimento no mês solicitado**, porque a API existente consulta despesas por vencimento. O script existente pode baixar referências passadas ou futuras conforme a última despesa paga; a camada supervisora só publica o documento que corresponde à despesa-alvo em matrícula, data de vencimento e competência quando disponível. Outros PDFs permanecem na pasta original do Sinai Connect. Se não houver referência no ERP, a validação se baseia em matrícula, concessionária e vencimento; o valor não é comparado automaticamente. Se a API não confirmar anexo, se houver vínculo ambíguo, ou se faltarem dados, registre como pendência; não declare quitação. A versão existente do coletor pode classificar ausência de fatura no período como em dia, portanto o supervisor registra "sem PDF localizado — conferir", e não gera atestado de quitação.

## Autonomia v0.1

- Planejamento pela API de despesas paginadas e vínculos existentes.
- Sincronização pelo endpoint do coletor apenas quando há vínculo pendente, no máximo uma tentativa em 12 horas (opcional em config).
- Fila persistente com ID da captura. Se perder resposta do POST de início, não reenviar de forma automática.
- Lotes de 1 a 5, um navegador. Reduz lote quando há falhas temporárias/login; aumenta após três lotes sem essas falhas.
- Uma repetição adicional de erros temporários classificados; intervalo de 4 horas antes de nova operação em pendências. Login bloqueia até o operador entrar.
- Evita publicar duplicatas; hash SHA-256 e revalidação do arquivo. Não sobrescreve PDF diferente.
- Arquiva apenas cópias criadas pelo agente identificadas por hash. Em caso de arquivo alterado manualmente, não sobrescreve nem move; confira o relatório atualizado.
- Memória de eventos e contadores de autoajuste. Não modifica o próprio código nem solicita modelos adicionais; a recuperação visual Gemini já presente no coletor continua disponível se você a configurou. Futuramente um modelo poderá propor patches, mas só após testes e autorização.
- Sem conexão remota, sem credenciais adicionais. A lista de endpoints permitidos não inclui anexação, alteração ou reset. O agente não lê tokens, cookies nem o perfil do Edge.

### Recuperação de interrupções

Ctrl+C encerra a supervisão, mas não cancela a busca do Sinai Connect. Ao rodar de novo, o agente verifica o ID persistido. Se o próprio servidor reiniciar e perder o ID, ou se o início de uma busca ficar inconclusivo, ele pausa. Confira no painel que não há captura ativa e que os resultados foram verificados; somente então use:

```powershell
.\.venv\Scripts\python.exe .\agente_agua\agente.py rodar --limite 3 --reconciliar
```

Não use essa opção se ainda existir uma captura em andamento. Não edite estado.json manualmente.

## Migração para outro PC

1. Finalize os lotes pendentes e feche o agente.
2. Copie o código do Sinai Connect (sem `.venv`, caches ou perfil do Edge) e a pasta `agente_agua`, incluindo `config.json` e `saida` se quiser preservar relatórios, PDFs, hashes, memória e histórico.
3. Faça backup controlado do cadastro SQLite, se necessário, em local privado e seguro, com o Sinai Connect desligado. O DPAPI do Windows protege tokens sob o usuário/computador de origem; não conte com a portabilidade deles. Configure o Superlógica e faça login no portal novamente no novo PC. Não transfira cookies ou perfis autenticados nem exponha a porta 8765 à rede.
4. No novo PC, recrie a `.venv`, instale `requirements-diagnostico.txt` do projeto (inclui Playwright), instale o Edge caso necessário. Inicie o Sinai Connect normalmente, valide o cadastro e rode novamente os passos 1 a 4 acima.
5. Depois da validação, use o Agendador de Tarefas do Windows para iniciar o agente durante a sessão do usuário, se desejado. Em caso de PC desligado, suspenso ou exigência de novo login, a captura não funciona até recuperar o ambiente.

## Escopo e limitações

O pacote foi desenvolvido **sobre o contrato de API da cópia fornecida**. Validação offline com o parser original e API simulada; não foi executado no Windows do usuário nem conectado às contas reais, não há garantia de que o portal está inalterado. A API atual não recebe referência exata no POST /api/buscas; por isso a filtragem estrita é feita depois do download. O agendamento não foi ativado no seu PC. Comece pelo relatório de planejamento e um lote pequeno, depois aprove a execução total.

A simulação é fictícia. Não utilize PDFs da demonstração no Superlógica.

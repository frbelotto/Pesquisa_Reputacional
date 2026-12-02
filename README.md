# Pesquisa Reputacional

Aplicação Python que pesquisa marcas parceiras e termos relacionados à reputação exclusivamente via feed RSS do Bing News. Para cada produto, avalia a relevância inicial dos resultados, gera um relatório Excel e pode enviá-lo por e-mail ao responsável.

## Estrutura

```text
.
├── main.py
├── parceiros/
│   ├── marcas.xlsx
│   └── responsaveis.xlsx
├── Resultados/
├── src/pesquisa_reputacional/
│   ├── app.py       # Leitura, consultas, coleta, avaliação e envio
│   ├── config.py    # Configurações e validação do .env
│   ├── email.py     # Envio SMTP
│   ├── evaluator.py # Etapa modular de avaliação (Strategy)
│   ├── model.py     # Modelo dos registros
│   ├── reports.py   # Relatórios Excel por produto (openpyxl)
│   └── engines/
│       └── bing.py  # Requisição e parsing do feed RSS do Bing News
├── tests/
├── .github/workflows/ci.yml
├── pyproject.toml
└── README.md
```

## Requisitos e instalação

- Python 3.11 ou superior (`>=3.11`)
- [uv](https://docs.astral.sh/uv/) (opcional)
- Acesso ao Bing News e ao servidor SMTP configurado (quando o envio de e-mail estiver ativo)

Na raiz do projeto, instale com `uv sync` ou com `python3 -m pip install --user .`.

## Execução

A execução usa `parceiros/marcas.xlsx` como entrada e grava os relatórios em `Resultados/`:

- Com uv: `uv run pesquisa-reputacional`
- Com Python instalado: `python3 main.py`

A coleta é sequencial via RSS (`format=rss`), reutilizando uma sessão HTTP persistente com retries, timeout e atraso entre requisições (sorteado entre 0,5 e 1,5 segundo por padrão).

## Configuração

As configurações de e-mail devem ser carregadas de `.env` na raiz do projeto ou na pasta pai. Use `.env.example` como modelo. As variáveis disponíveis são:

- `EMAIL_ENABLED` (opcional; padrão `true` no código, mas vem como `false` no `.env.example` para evitar envios acidentais em execuções locais)
- `EMAIL_SENDER` (obrigatória apenas quando `EMAIL_ENABLED=true`)
- `SMTP_HOST` (obrigatória apenas quando `EMAIL_ENABLED=true`)
- `SMTP_PORT` (obrigatória apenas quando `EMAIL_ENABLED=true`)
- `EMAIL_CC` (opcional; padrão vazio)
- `EMAIL_SIGNATURE` (opcional; padrão vazio, usada ao final do corpo do e-mail)

Quando `EMAIL_ENABLED=false`, não é necessário configurar servidor SMTP: a execução gera alertas (`WARNING`) no log informando que o envio está desativado e salva todos os relatórios localmente. Quando `EMAIL_ENABLED=true`, os relatórios são todos salvos antes do início dos envios; falhas pontuais de SMTP são registradas no log sem interromper os demais produtos e resumidas ao final.

As demais configurações ficam em `src/pesquisa_reputacional/config.py`, incluindo caminhos, limite de resultados, período, timeout, retries e atraso.

Para executar sem enviar e-mail em um uso programático, passe `Config(email_enabled=False)` ao chamar `main`.

## Arquivos de entrada

`parceiros/marcas.xlsx` deve conter `MARCA` e `PRODUTO`. É possível informar vários produtos na mesma célula, separados por vírgula ou ponto e vírgula.

Cada marca é combinada com estes termos fixos:

- `acusada`
- `corrupção`
- `denuncia`
- `investigada`
- `condenada`
- `assédio`
- `fraude`
- `Recuperação Judicial`

`parceiros/responsaveis.xlsx` deve conter `PRODUTO`, `RESPONSAVEL` e `EMAIL`. A execução valida todos os produtos antes de pesquisar e falha se algum não tiver responsável cadastrado.

## Avaliação modular (Strategy)

Antes da geração das planilhas, os registros passam por uma etapa de avaliação definida pelo protocolo `RecordEvaluator` em `src/pesquisa_reputacional/evaluator.py`. A estratégia padrão (`BrandMentionEvaluator`) verifica se a marca aparece no título ou no resumo sem descartar nenhum registro:

- `relevância = "alta"` quando a marca é encontrada no título ou resumo;
- `relevância = "revisar"` quando não é encontrada (ex.: resultados tangenciais), mantendo o registro para auditoria e ordenando os mais relevantes no topo.

Essa arquitetura permite plugar futuramente um avaliador baseado em IA passando uma implementação customizada para `main(evaluator=...)` sem alterar o restante do fluxo.

## Saída

É gerado um arquivo Excel por produto em `Resultados/`, com nomes como `pesquisa_bing_AFILIADOS_20261019_120000.xlsx` (evitando sobrescritas no mesmo segundo). O mesmo arquivo é anexado ao e-mail do responsável quando `email_enabled` está habilitado.

O relatório preserva as colunas `fonte`, `marca`, `produto`, `sufixo`, `consulta`, `título`, `resumo`, `origem`, `data_publicação`, `data_texto`, `link`, `data_coleta`, `status_http`, `status`, `erro`, `relevância` e `observação`. Consultas sem resultado, bloqueios e falhas permanecem registrados para auditoria.

Todas as referências de data e hora geradas pela aplicação (`data_publicação` convertida do RSS, `data_coleta` e o timestamp no nome do arquivo Excel) são padronizadas no fuso horário de Brasília (`America/Sao_Paulo`, com `tzdata` instalado automaticamente no Windows).

## Testes e CI

Os testes unitários e integrados não acessam o Bing nem o SMTP real. Execute a suíte com:

```bash
uv run pytest -v
```

O repositório inclui o workflow `.github/workflows/ci.yml` para executar automaticamente a suíte em `push` e `pull_request` nas versões Python 3.11 e 3.12.

## Observações

O feed RSS do Bing News não é uma API pública comercial garantida e traz aviso de uso pessoal/não comercial em seu cabeçalho XML. Alterações de layout, CAPTCHA, limitação de requisições e políticas de rede podem afetar os resultados; respostas HTML ou de desafio retornadas com HTTP 200 são registradas como `status="blocked"`.

# Tutorial: testar e colocar o monitor em funcionamento

Execute os comandos na raiz do repositório. Os passos 1 e 2 não consultam APIs nem enviam mensagens. Os passos seguintes usam serviços reais e estão identificados abaixo.

## 1. Instalar

Se você já tem este repositório aberto, não precisa cloná-lo novamente. Em outra máquina:

```bash
git clone https://github.com/lucasboot/travel-deal-watcher.git
cd travel-deal-watcher
```

Em Linux/macOS com Python 3.12:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Sempre ative `.venv` ao abrir outro terminal. Se o comando `travel-deal-watcher` não for encontrado, use `python -m travel_deal_watcher` com os mesmos argumentos.

## 2. Testar sem credenciais e sem consumir cotas

```bash
python -m pytest -q
python -m ruff check src tests
travel-deal-watcher --config config.yaml validate-config
travel-deal-watcher --config config.yaml plan
```

Resultados esperados nesta versão: 73 testes passam, Ruff informa `All checks passed!`, a configuração retorna `Configuração válida.` e `plan` imprime as consultas planejadas em JSON. Os testes usam mocks. `plan` não executa nem reserva as consultas que mostra, e não comprova que as fontes têm preços para essas rotas.

## 3. Testar o feed real sem Telegram e sem APIs de tarifas

Este comando acessa apenas o RSS configurado:

```bash
TELEGRAM_BOT_TOKEN='' TELEGRAM_CHAT_IDS='' \
WATCHER_STATE_PATH=data/rss-test.json \
travel-deal-watcher --config config.yaml run --mode promotions
```

Espere `errors: 0` no resultado. `promotions: 0` é válido: o feed pode não conter uma publicação sobre a China. A primeira execução guarda as publicações existentes sem notificá-las. O arquivo `data/rss-test.json` contém o estado desse teste e fica ignorado pelo Git.

## 4. Configurar e testar o Telegram

Crie `.env` apenas se ainda não existir, preservando suas credenciais:

```bash
test -f .env || cp .env.example .env
```

No Telegram, abra `@BotFather`, envie `/newbot` e siga os passos para criar seu bot. Guarde o token recebido em `.env`. Abra uma conversa com o bot criado e envie `/start`.

Edite `.env` com seu token de bot e os IDs dos chats autorizados:

```dotenv
TELEGRAM_BOT_TOKEN=seu_token
TELEGRAM_CHAT_IDS=seu_chat_id
```

Para descobrir o ID da conversa com seu bot, depois de preencher o token e enviar `/start`, execute este trecho. Ele consulta o Telegram e imprime somente os nomes/IDs encontrados, sem imprimir o token:

```bash
python - <<'PY'
import os
import httpx
from travel_deal_watcher.config import load_dotenv

load_dotenv()
token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
if not token:
    raise SystemExit("Preencha TELEGRAM_BOT_TOKEN em .env primeiro.")
try:
    response = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20)
    payload = response.json()
except (httpx.HTTPError, ValueError):
    raise SystemExit("Não foi possível consultar o Telegram. Verifique conexão e token.") from None
if not payload.get("ok"):
    raise SystemExit("Telegram recusou a consulta. Confira o token do bot.")
chats = {}
for update in payload.get("result", []):
    message = update.get("message") or update.get("channel_post") or {}
    chat = message.get("chat", {})
    if "id" in chat:
        chats[chat["id"]] = chat.get("title") or chat.get("first_name") or chat.get("type")
for chat_id, name in chats.items():
    print(name, chat_id)
if not chats:
    print("Nenhuma conversa encontrada. Envie uma nova mensagem ao bot e execute novamente.")
PY
```

Copie o ID da conversa desejada para `TELEGRAM_CHAT_IDS` em `.env`.

Para vários destinatários, separe os IDs por vírgula. Inicie uma conversa com seu bot antes do teste; para grupos, adicione o bot ao grupo e verifique que ele pode enviar mensagens. Confira também `telegram.enabled: true` no YAML. Não publique `.env` nem inclua os valores em issues ou logs.

O comando abaixo **envia um resumo real para todos os chats configurados**, mesmo se ainda não houver ofertas. Ele não consulta provedores de tarifas nem RSS:

```bash
WATCHER_STATE_PATH=data/telegram-test.json \
travel-deal-watcher --config config.yaml run --mode digest
```

Resultado esperado: a mensagem chega e `alerts: 1` indica que o resumo foi entregue a todos os destinatários. Sem credenciais, o texto aparece apenas no terminal e `alerts` fica zero. Repetir o comando com o mesmo estado no mesmo dia não deve duplicar o resumo. Para diagnosticar, consulte `deliveries` em `data/telegram-test.json`: `sent` confirma entrega, `failed` indica rejeição, `unknown`/`pending` exigem conferência manual, pois o monitor evita reenviar entregas incertas.

## 5. Validar tarifas reais com cota limitada

Revise [as fontes e limitações](source-validation.md). Obtenha uma conta/token da Travelpayouts Data API e/ou uma chave do plano gratuito SerpApi. Configure somente as fontes que pretende usar, sem ativar planos pagos ou compra automática de créditos.

Preencha em `.env` os tokens correspondentes:

```dotenv
TRAVELPAYOUTS_TOKEN=seu_token
SERPAPI_API_KEY=sua_chave
```

Após revisar os termos, acrescente, para cada fonte escolhida:

```dotenv
WATCHER_TRAVELPAYOUTS_TERMS_ACCEPTED=true
WATCHER_SERPAPI_TERMS_ACCEPTED=true
```

Uma fonte não utilizada pode ser desabilitada com `WATCHER_TRAVELPAYOUTS_ENABLED=false` ou `WATCHER_SERPAPI_ENABLED=false`. Mantenha as demais configurações em `config.yaml`.

```bash
travel-deal-watcher --config config.yaml run --mode source-check
```

**Este passo faz consultas reais.** A validação pode consumir até oito consultas Travelpayouts e até dez buscas SerpApi, sujeitas ao cache, à cota restante e ao orçamento mensal local. A SerpApi é bloqueada se o plano gratuito não puder ser confirmado. Uma nova execução manual permite tentar novamente após uma falha, inclusive dentro da hora anterior. Cada tentativa continua sujeita às cotas; evite repetições sem necessidade.

Inspecione somente a seção de validação do estado:

```bash
python - <<'PY'
import json
from pathlib import Path

state = json.loads(Path('data/state.json').read_text())
print(json.dumps(state['validation'], indent=2, ensure_ascii=False))
PY
```

Cada fonte precisa de `passed: true`. `errors: 0` ou uma execução verde não significam que houve cobertura: a API pode ter retornado uma lista vazia. Leia `reason`, `usable_prices` ou `complete_round_trips`. Sem dados utilizáveis, a fonte permanece bloqueada. A Travelpayouts fornece preços indicativos e não dispara alertas imediatos de tarifa; esses alertas dependem de preços recentes e itinerários completos da SerpApi.

Depois da aprovação de uma fonte:

```bash
travel-deal-watcher --config config.yaml run --mode discovery
travel-deal-watcher --config config.yaml run --mode fares
travel-deal-watcher --config config.yaml opportunities
travel-deal-watcher --config config.yaml run --mode digest
```

`discovery` consulta Travelpayouts; `fares` consulta SerpApi; ambos podem gastar cota. `digest` e `opportunities` usam somente o estado salvo. `opportunities` imprime combinações, pontuações e pendências em JSON; `[]` significa que ainda não há combinações utilizáveis no cache. Não receber alerta pode ser normal: orçamento, duração, escalas, deduplicação e disponibilidade dos dados precisam permitir a oferta. Não apague o estado de produção para contornar a cota ou a deduplicação.

## 6. Executar no GitHub Actions

Abra o repositório no GitHub e acesse **Settings → Secrets and variables → Actions**.

Em **Secrets**, cadastre os valores que usar: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS`, `TRAVELPAYOUTS_TOKEN`, `SERPAPI_API_KEY`. `STATE_HASH_SECRET` é opcional, conforme o README. Nunca coloque tokens em Variables.

Em **Variables**, configure `WATCHER_TRAVELPAYOUTS_TERMS_ACCEPTED` e/ou `WATCHER_SERPAPI_TERMS_ACCEPTED` como `true` somente depois da revisão dos termos. Para fontes não utilizadas, configure a respectiva variável `*_ENABLED=false`. O orçamento SerpApi padrão é 200 buscas/mês; `WATCHER_SERPAPI_MONTHLY_BUDGET` pode reduzi-lo.

Na aba **Actions**:

1. Confira a execução **CI**: lint, testes e validação do YAML devem passar.
2. Abra **Monitor → Run workflow**, selecione a branch `main` e o modo `digest`. Confira a entrega no Telegram e o passo `Persist sanitized state`.
3. Rode **Monitor** com modo `source-check`. Confira os logs e `validation` em `data/state.json` na branch `watcher-state`.
4. Depois da validação, rode **Monitor** com modo `due`. Confira consultas, falhas e gravação do estado.
5. Acompanhe as próximas execuções agendadas na aba Actions. O cron solicita uma rodada a cada 3 horas; a aplicação aplica os intervalos de cada tarefa: promoções a cada 3 horas, Travelpayouts a cada 6 horas e SerpApi a cada 24 horas, respeitando cache, cotas e validação das fontes.

Cada comando local executa um ciclo e termina; ele não fica monitorando em segundo plano. Para monitoramento contínuo, use o agendamento do Actions.

O estado local e o estado do Actions são independentes: validar localmente não libera automaticamente os provedores no GitHub. Evite manter os dois monitores ativos com a mesma chave de API; o controle local de consumo não é compartilhado entre eles.

Se o repositório for público, a branch `watcher-state` também expõe rotas, datas e preços pesquisados. Tokens e IDs de chat não fazem parte desse estado. Se o push dessa branch for bloqueado por regras do repositório, ajuste as permissões de escrita do workflow e as regras aplicáveis antes de deixar o monitor agendado funcionar.

## Como saber que terminou

O MVP estará validado operacionalmente quando os testes e a CI passarem, pelo menos uma fonte retornar dados reais utilizáveis, o resumo chegar ao Telegram e duas execuções do Actions preservarem o mesmo estado sem duplicar mensagens. Até esse teste com suas contas, a implementação dos adaptadores não é confirmação de cobertura das rotas.

## Estratégias da viagem China 2027

Consulte o [diagnóstico e guia das estratégias](china-2027.md) para os novos parâmetros. Os testes offline incluem a composição e a entrega das oportunidades. `travel-deal-watcher --config config.yaml opportunities` recalcula a comparação dos dados salvos sem chamadas externas. Alertas parciais não equivalem a tarifas completas recomendadas. A validação operacional com contas reais continua pendente.

## Problemas comuns na primeira execução

- **`python3.12` não existe:** confira `python3 --version`; se já for 3.12 ou superior, use `python3 -m venv .venv`.
- **Comando não encontrado:** execute `source .venv/bin/activate` e confirme a instalação com `python -m pip install -e '.[dev]'`.
- **`queries: 0`:** verifique tokens, `terms_accepted`, fonte habilitada e `validation` no estado. No modo `due`, o intervalo pode ainda não ter vencido. Cache/cota também podem impedir consultas.
- **Sem alertas completos:** as fontes podem não confirmar proteção da conexão ou cobranças obrigatórias. Veja `issues` e `warnings` em `opportunities`; preço recente não remove essas pendências.
- **Telegram não recebe:** confirme `/start`, chat ID, token, permissões do grupo e o status de `deliveries`.
- **Workflow falha no push do estado:** verifique permissões de escrita do GitHub Actions e regras da branch `watcher-state`.
- **Workflow verde sem ofertas:** isso confirma execução, não cobertura de tarifas. Consulte os contadores e a validação da fonte.

## HTTP 400 na consulta de retorno da SerpApi

A chamada de retorno deve reenviar o contexto da busca original (rota, datas, moeda, localização, classe e passageiros), além de `departure_token`. O adaptador compartilha a montagem desses parâmetros entre ida e volta nos modos `source-check` e `fares`. A validação também limita seu consumo por execução, sem usar consultas históricas como um bloqueio permanente. O teto mensal e o histórico não são apagados.

Depois de atualizar a `main`, crie uma **nova execução** de **Monitor → Run workflow → source-check**. A opção de reexecutar uma execução antiga utiliza a revisão antiga do código. A validação manual SerpApi pode tentar novamente imediatamente após a falha: `source-check` pode ignorar o cache local de validação, mantendo teto mensal, limite por hora e cota restante do plano gratuito. As buscas automáticas continuam usando o cache. Não apague o estado para forçar nova consulta.

`travelpayouts passed=False reason=no usable cached prices returned` significa ausência de preços utilizáveis nas consultas realizadas, não falha de autenticação nem prova de ausência de voos. A Travelpayouts e a SerpApi são validadas separadamente.

## Verificar exclusivamente o envio ao Telegram pelo Actions

Em **Actions → Monitor → Run workflow**, selecione `main` e modo **`telegram-test`**. Cada execução manual cria uma mensagem de teste nova para os chats configurados, mesmo que o resumo diário já tenha sido enviado. Esse modo não chama fontes de tarifas nem RSS.

O esperado é receber “Teste de conexão — Travel Deal Watcher”, com `alerts: 1`, `errors: 0` e log `telegram delivery ... status=sent`. Se faltarem Secrets, houver rejeição ou resultado de rede incerto, a execução termina com `errors: 1` e o log explica o status. Tokens e IDs de chat não são impressos pelo diagnóstico de entrega.

Nos demais modos, `alerts` conta apenas mensagens novas cuja entrega foi confirmada a todos os destinatários. `reason=already_sent` significa que o estado já registrava a entrega; não há nova chamada ao Telegram nem incremento de `alerts`. Mensagens com entrega incerta continuam sem reenvio automático.

Uma execução `all` verde também não libera as fontes automaticamente: se os logs mostrarem `skipped until ... a live source check passes`, ainda é necessário obter `passed=True` no `source-check`. Nas versões anteriores, `reason=cached` também impedia repetir a validação SerpApi. Na versão atual, uma nova execução manual de `source-check` não exige esperar essa hora. A Travelpayouts continua com cache de 24h; sua validação é independente da SerpApi.

## Confirmar que o agendamento funciona

No histórico **Actions → Monitor**, os títulos identificam o evento: `schedule` é automático e `workflow_dispatch` é manual. O cron atual solicita rodadas às **02:13, 05:13, 08:13, 11:13, 14:13, 17:13, 20:13 e 23:13**, em Fortaleza (UTC−3). O resumo diário fica elegível às 8h e normalmente acompanha a rodada das 08:13. A aba **Summary** de cada execução mostra o acionamento, a revisão do código e os últimos ciclos registrados em horário de Fortaleza.

Em 09/12/2026, o histórico mostrou mais de quatro horas sem evento `schedule`, apesar de o workflow estar ativo e aceitar disparos manuais. Não foi identificado erro de sintaxe, branch padrão incorreta ou execução presa. Na investigação, o cron foi alterado de `17,47` para `13,43` para renovar o registro do agendamento, conforme o procedimento descrito na [documentação do GitHub](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows#scheduled-workflow-stopped-running). Essa foi uma tentativa de recuperação, não prova da causa nem garantia de pontualidade. Depois, a frequência foi reduzida para cada 3 horas para adequar o monitoramento às cotas gratuitas; essa redução também não comprova a recuperação do gatilho automático.

A recuperação só deve ser confirmada por novos eventos **`schedule`** usando a revisão atual, seguidos por execuções periódicas. CI verde, `workflow_dispatch` bem-sucedido e teste de Telegram não comprovam que o agendador funciona. O GitHub informa que eventos agendados podem atrasar ou ser descartados sob carga; se a irregularidade persistir, é necessário investigar o acionamento na plataforma ou adotar outro agendador, sem afirmar que o código da aplicação corrigiu o serviço externo.


## Branch de estado

A `watcher-state` armazena somente `data/state.json`: histórico operacional, cache,
contadores locais de consultas, validação das fontes e deduplicação de alertas.
O código e a configuração executados vêm da `main`. Se a branch não existir, o
workflow cria uma branch órfã, sem copiar o código da aplicação, e salva o estado
na primeira execução. Falhas ao consultar o remoto interrompem a preparação,
em vez de serem interpretadas como ausência da branch.

Reiniciar o estado exige uma nova execução de `source-check` para validar as fontes.
Também apaga os contadores locais; isso não reinicia as cotas do provedor.
Um resultado `sent` no `telegram-test` significa que a API aceitou a mensagem
para o destino configurado em `TELEGRAM_CHAT_IDS`, não que o usuário confirmou
a visualização no chat esperado.

## Apresentação das mensagens

Alertas e resumos separam cada passagem em blocos: cidades e aeroportos da ida e
volta, período, valor por pessoa e link, seguidos dos detalhes logísticos.
`11/10/2027 a 25/10/2027 (14 dias)` conta a diferença entre a saída na ida e a
saída na volta. A chegada final aparece em outro período quando os horários
necessários estão disponíveis. Somente ida mostra apenas a data de saída;
stopovers continuam em noites.

O link da fonte tem preferência. Sem ele, a mensagem oferece uma busca alternativa
no Google Flights com rota e datas, sem garantir a mesma tarifa. Open-jaw e
multidestinos oferecem buscas separadas de ida e volta quando falta um link
completo. Publicações genéricas apontam para a publicação original, sem inventar
datas. Mensagens longas são numeradas e divididas preservando linhas e links que
cabem em uma parte. O modo `digest` permite conferir a apresentação com os dados
já salvos, sem consumir consultas de voos; um resumo já enviado no dia continua
sujeito à deduplicação.

Os links alternativos usam o parâmetro estruturado `tfs` do Google Flights para
preencher aeroportos e datas; uma busca textual com `q` não é suficiente. O teste
de regressão compara a codificação com um link de ida e volta confirmado pelo
usuário. Links estruturados recebidos da fonte são preservados. O bloco de
proteção, bagagem não informada, taxas, fonte e última verificação foi retirado dos
detalhes por passagem; esses dados permanecem no estado e nas validações.

As mensagens omitem campos sem informação e não exibem uma seção `Detalhes`
vazia. Mostram duração, conexões, companhia e horários somente quando disponíveis.
A classificação numérica, motivos técnicos, listas de pendências/observações e
rodapés repetitivos ficam fora do Telegram; os dados, o ranking e as validações
continuam no monitor. A logística mostra apenas custos e deslocamentos existentes,
sem repetir o total quando não há custo adicional conhecido. O título continua
distinguindo combinações parciais de itinerários recomendados.

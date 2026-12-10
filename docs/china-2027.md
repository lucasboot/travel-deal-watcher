# China em outubro de 2027: diagnóstico e implementação

## Diagnóstico anterior à implementação

O projeto Python já tinha fronteiras úteis: `models.py`/`config.py` validam YAML e variáveis de ambiente; `planner.py` distribui rotas/datas e reserva cota; `providers/` normaliza RSS, Travelpayouts e SerpApi; `evaluation.py` avalia uma ida e volta; `pipeline.py` coordena execução e entrega; `state.py` persiste JSON com lock e substituição atômica. O Telegram já registra entregas por destinatário pseudonimizado. GitHub Actions conserva o estado numa branch própria.

Foram reaproveitados esses componentes e dependências. O avaliador antigo continua disponível no modo genérico. As lacunas eram o modelo de uma única ida e volta, exclusão de GRU/GIG, datas relativas, ausência de composição, feriados, acesso regional, proteção explícita e comparação ponderada.

## Etapas executadas

1. Adicionar `journey` ao YAML/Pydantic, com valores padrão que mantêm configurações antigas válidas. O exemplo passa a outubro de 2027, 14–21 dias, retorno até 10/11 e destinos ordenados por Shenzhen.
2. Expandir o planejamento para passagens completas, Brasil–intermediário e intermediário–China. Separar calendário de ida e volta de calendário só de ida, com rotas reversas. Manter os limites operacionais existentes.
3. Criar `itineraries.py`, sem acesso à rede, para combinar duas idas e voltas e caminhos de até quatro bilhetes só de ida; aceitar endpoints diferentes no modelo de bilhete. Não há soma das pernas de uma mesma ida e volta.
4. Validar a viagem inteira: orçamento, moeda, passageiros/classe, datas locais, cronologia, visita ao destino, feriados, taxas obrigatórias, intervalos, MCT informado e deslocamento explícito entre aeroportos diferentes.
5. Separar elegibilidade de pontuação. Comparar alternativas com componentes ponderados e explicáveis, incluindo custo efetivo com estimativas externas. Preservar alternativas mais seguras mesmo quando um resultado da mesma rota/data custa menos.
6. Integrar oportunidades ao ciclo existente e ao estado, alertas parciais/completos e reavisos por preço, pontuação ou melhoria da evidência. Dividir mensagens grandes preservando o controle de entrega por parte e destinatário.
7. Acrescentar busca complementar dirigida, TTL dos resultados, limites de combinações e alertas, testes offline e comando de inspeção local.

## Configuração e regras

`journey.enabled: false` mantém as buscas e o avaliador genéricos anteriores. `true` ativa a viagem configurada; os orçamentos dessa modalidade exigem BRL. Não é necessário alterar credenciais, Secrets ou workflows.

- `origins` define prioridade e `positioning_mode` (`bus`, `miles`, `external`). NAT é a residência; REC é preferencial e GRU/GIG/SSA/FOR exigem posicionamento. GRU/GIG usam milhas como possibilidade; para Salvador (SSA) e Fortaleza (FOR), o meio de posicionamento fica indefinido (`external`), sem presumir milhas disponíveis. Esses custos domésticos permanecem fora do orçamento internacional, com dependência logística sinalizada. As mensagens cobrem ida e retorno, antecedência, taxas e disponibilidade não confirmadas. O sistema não reserva nem pesquisa milhas ou ônibus.
- Os stopovers prioritários continuam Roma e Paris (prioridade 100), seguidos por Madri/Lisboa/Milão (70), Hanói/Ho Chi Minh (60) e as alternativas Istambul/Doha/Dubai (50). As inclusões são apoiadas pelos programas oficiais da [Turkish Airlines em Istambul](https://www.turkishairlines.com/en-us/flights/stopover), [Qatar Airways em Doha](https://www.qatarairways.com/en/offers/qatar-stopover.html) e [Emirates em Dubai](https://www.emirates.com/br/portuguese/discover-dubai/dubai-stopover/). Isso justifica explorar essas opções, sem afirmar frequência estatística de promoções, disponibilidade para outubro de 2027 ou elegibilidade a benefícios. Foram cadastrados também os fusos e as palavras-chave do RSS dessas cidades. A franquia de consultas permanece igual, portanto a ampliação das rotas distribui a mesma cota entre mais alternativas.
- `departure_start`, `departure_end`, `return_by` são limites absolutos. `trip.duration_*` limita a viagem completa até o desembarque no Brasil. Datas de bilhetes internos podem ter duração menor. `preferred_arrival_from` participa da pontuação; chegada em 8–9/10 é permitida, com prioridade inferior.
- `holidays` bloqueia sobreposição da **permanência** no destino com o intervalo inclusivo, usando o fuso do aeroporto. Uma conexão aeroportuária curta não é tratada como permanência turística. Golden Week está cadastrada para aeroportos continentais, sem bloquear automaticamente Hong Kong ou a saída do Brasil. Horário local sem fuso conhecido impede recomendação.
- `timezones` converte horários locais sem offset dos provedores. Horários com offset são convertidos para o fuso do aeroporto, inclusive para a mudança de data. Aeroportos novos que não estejam nesse mapa podem produzir resultados incompletos.
- `maximum_brl` é obrigatório. As referências `outer_reference_brl` e `inner_reference_brl` são informativas e nunca eliminam uma combinação. R$ 2.500 + R$ 7.500 é válido. As faixas excelente/boa/desejada são explicadas no resultado.
- `mandatory_extra_brl` e `checked_baggage_brl` são adicionais por pessoa por bilhete. O primeiro entra no orçamento internacional; o segundo permite apresentar a versão com bagagem. Bagagem desconhecida não é tratada como grátis. `mandatory_costs_included` deve ser verdadeiro para recomendar: significa que o preço mais os adicionais conhecidos cobrem todas as cobranças obrigatórias.
- `access` contém estimativas **externas** por pessoa para acesso à região de interesse e rotas internas explícitas (`SZX-HKG`, por exemplo). `cost_brl`/`hours` ausentes continuam desconhecidos. Os exemplos não inventam preços de trem/voo. `conditional_airports` exige estimativa conhecida para avaliar Pequim/Xangai. Um open-jaw exige estimativa de custo e tempo para a rota entre os aeroportos, além de margem de 24h. A estimativa HKG–Shenzhen não substitui uma estimativa de HKG–Chongqing.
- O custo efetivo soma preços internacionais e estimativas regionais conhecidas; o teto de R$ 10.500 aplica-se ao componente internacional. Valores externos desconhecidos continuam sinalizados: o custo efetivo pode ser apenas um subtotal. Posicionamento doméstico não é somado a nenhum desses valores.
- `connections.minimum_layover_hours` vale como referência mínima protegida (3h). O MCT informado em um segmento pode elevar esse mínimo. Mesmo com companhia igual, bilhetes distintos recebem o mínimo `independent_min_hours` (24h). Proteção desconhecida também recebe essa margem; a incerteza permanece visível. Troca de aeroporto numa conexão sem deslocamento documentado impede recomendação.
- `separate_tickets_enabled` desativa a composição quando falso. Stopovers de duas a quatro noites são **candidatos** até que `viable_stopover_airports` dos bilhetes envolvidos confirme a viabilidade de entrada/acesso à cidade. Só stopovers confirmados recebem bônus de cidade. Imigração e regras de entrada não são verificadas por essas APIs.
- Duração e quantidade de conexões são preferências no modo da viagem. O filtro rígido de 36h e duas conexões continua no modo genérico, mas não é enviado às buscas da viagem. `preferred_segment_hours` gera observações, sem eliminar voos longos.
- `weights` permite mudar a importância de preço efetivo, destino, origem, stopover confirmado, chegada preferida, duração de voos/esperas, conexões, proteção, acesso e qualidade. Os componentes têm escala 0–1 multiplicada pelo peso. A pontuação não supera restrições obrigatórias. Candidatos recomendáveis aparecem primeiro.

A Golden Week foi verificada na [publicação oficial do governo chinês](https://english.www.gov.cn/policies/latestreleases/202611/06/content_WS6aed74dcc6d00ca5f9a0e22e.html), que lista 1–7/10/2027. Para HKG, a data de entrada posterior na China continental continua dependendo do planejamento terrestre do viajante; o aeroporto não prova essa data.

## Cobertura das estratégias e limites das fontes

| Estratégia | Implementação | Limite atual |
|---|---|---|
| A: passagem completa | Calendário e detalhes de ida/volta existentes, agora com destinos e regras da viagem | Proteção e cobranças obrigatórias não são comprovadas automaticamente |
| B: duas idas e voltas | Busca dos dois componentes e combinação local, com segurança nos dois sentidos | É preciso que as duas fontes tenham datas compatíveis e observações ainda válidas |
| C: multidestinos/open-jaw | Calendários/detalhes só de ida e composição de até quatro bilhetes; modelo aceita retorno por outro aeroporto | Não há coletor nativo de tarifa multidestinos emitida num bilhete único; não se afirma cobertura dessa modalidade |
| D: stopovers asiáticos | Mesma busca/composição, com HAN/SGN configurados e substituíveis | Não exige Vietnã; a viabilidade de entrada não é inferida de uma conexão longa |
| E: posicionamento | GRU/GIG participam da busca e exibem dependência externa | Disponibilidade de milhas, taxas e conexão doméstica não são confirmadas |

O [calendário SerpApi](https://serpapi.com/google-flights-calendar-api) oferece ida e volta ou só ida; os [detalhes](https://serpapi.com/google-flights-api) oferecem tokens para continuar a seleção. Na ida e volta, o preço da opção de retorno selecionada é utilizado quando disponível. Sem esse preço, o preço de calendário permanece indicativo. Na só ida, usa-se o preço detalhado daquela passagem. **Consulta recente não significa tarifa emitida ou reserva garantida.**

Os adaptadores deixam proteção, cobranças obrigatórias e bagagem desconhecidas quando não há evidência explícita. Assim, resultados reais desses adaptadores podem permanecer parciais, mesmo com horários completos e preço recente. Não foi acrescentado um campo de API imaginário nem presumida proteção por codeshare/companhia. A recomendação completa é conservadora e só ocorre quando o modelo contém a evidência exigida. O projeto ainda não fornece um fluxo automatizado para obter todas essas confirmações do vendedor.

Travelpayouts continua sendo cache de buscas de usuários, não inventário completo. Respostas vazias significam ausência de dados naquela consulta; não comprovam ausência de voos ou venda ainda não aberta. Não há detector confiável de abertura do calendário de cada companhia. RSS fornece promoções genéricas separadas dos preços datados; agora também inclui palavras configuráveis de cidades intermediárias.

Não foi confirmada uma API/feed pública apropriada para Viagens Imperdíveis ou Passagens Imperdíveis. Não foram adicionados coletores HTML ou integrações pagas. A integração RSS já existente é Melhores Destinos. A validação autenticada de tarifas continua dependendo das contas do operador; não foi executada nesta alteração, nem foram enviados alertas reais.

## Eficiência, estado e notificações

Cada ciclo SerpApi usa até dois calendários: um de ida e volta e outro só de ida. Detalhamento só ocorre para preços promissores, com reserva prévia da cota. A conta precisa continuar gratuita. Há teto local de 200 buscas/mês e 50/hora, mais a cota restante informada pelo provedor. Calendários e detalhes consomem reservas separadas. Não aumente a frequência esperando cobertura exaustiva: a franquia gratuita é pequena para todas as combinações.

As rotas começam pelos destinos/cidades prioritários e se expandem por cursores. Durações completas cobrem a faixa inteira progressivamente; componentes internos podem ter durações menores. Um componente Brasil–intermediário recente direciona parte das consultas seguintes ao componente complementar, reservando noites e tempo de voo de forma heurística. Essa aproximação planeja a consulta; o validador exige os horários reais para recomendar. Cache de consulta e TTL de tarifa são coisas distintas. A validação manual SerpApi pode repetir consultas de validação dentro da validade do cache local para recuperar falhas, mas preserva todas as cotas e contabiliza cada tentativa. Cada calendário aparece no máximo uma vez por execução manual; o cache do monitoramento automático permanece ativo. Resultados locais expiram em 48h por padrão. `candidate_limit` e `max_combinations` limitam o trabalho local.

O estado antigo é lido sem reset: `opportunities` e `opportunity_alerts` são adicionados como coleções vazias. Cotas, histórico e entregas existentes permanecem. A comparação atual é recalculada a cada execução de tarifas. O comando abaixo recalcula sem rede usando o estado salvo:

```bash
travel-deal-watcher --config config.yaml opportunities
```

`notify_partial` controla alertas de componentes/composições ainda não verificadas, limitado por `max_alerts_per_cycle`. Resultados que violam datas, feriados, cronologia ou segurança não são alertados como oportunidades parciais. O YAML de exemplo habilita as parciais, pois as fontes podem não comprovar todos os requisitos de recomendação.

A identidade estável usa rota, datas, classe e passageiros, sem preço ou fonte. Variantes de horários/proteção são avaliadas antes de selecionar a melhor para aquela identidade. Reaviso exige queda de preço configurada, ganho de pontuação suficiente ou melhoria de evidência/disponibilidade. Alterações apenas no horário da consulta não geram alertas. Partes de mensagens grandes têm estado de entrega individual; falha ambígua não é repetida automaticamente.

O resumo diário legado continua disponível como listagem de preços indicativos/publicações; ele não equivale à classificação de itinerários completos. O campo `confidence`, as pendências e a origem de cada valor devem ser preservados ao interpretar esse resumo.

## Validação

```bash
python -m pytest
python -m ruff check src tests
travel-deal-watcher --config config.yaml validate-config
travel-deal-watcher --config config.yaml plan
travel-deal-watcher --config config.yaml opportunities
```

Os testes cobrem orçamento combinado flexível, taxas/bagagem, fusos/Golden Week, turismo versus trânsito, proteção/MCT, self-transfer nos dois sentidos, dois stopovers, open-jaw, quatro bilhetes só de ida, posicionamento com milhas, estimativas desconhecidas, preferências versus restrições, ranking, cache/cota, composição integrada, migração aditiva de estado e entrega/deduplicação de mensagens divididas. Nenhum teste chama fontes externas ou Telegram.

### Complementos saindo do Brasil

O resumo só destaca um componente intermediário–China quando há também uma
tarifa Brasil–intermediário compatível, dentro do orçamento combinado. A ausência
de preço não gera link de Natal por padrão: esses componentes são contados em
uma linha de pendências. A classificação considera os dois preços e as mesmas
preferências de segurança e logística. Valores indicativos continuam marcados
como parciais, e ausência de resultado não comprova ausência de voos.

A comparação pesquisa três origens por ciclo (`comparison_origins_per_cycle`),
começando por NAT/REC/GRU e depois GIG/SSA/FOR, mantendo o mesmo componente para
as duas rodadas antes de explorar o próximo. Reutiliza cache, tarifas salvas e
outros intermediários descobertos. A cobertura depende dos resultados e das
execuções; não se apresenta uma comparação parcial como pesquisa exaustiva.

As datas reservam stopovers na ida e na volta e incluem a chegada final ao Brasil
no cálculo da duração. `journey.planning_flight_days` (padrão: 1) é a margem em
dias para planejar consultas quando faltam horários. Tarifas encontradas passam
pelas validações existentes, inclusive feriados e segurança dos bilhetes.

A SerpApi roda automaticamente uma vez por dia. O ciclo consulta primeiro os
calendários (três origens e uma exploração quando há componente promissor) e só
depois gasta o saldo em detalhes das melhores combinações. O teto é de 6 consultas
por ciclo, incluindo detalhes. São até 186 automáticas em 31 dias, mais uma reserva
configurável de 14 consultas manuais, dentro do teto local de 200. O ritmo diário
é reduzido conforme os dias restantes, o histórico local e o saldo gratuito
verificado no provedor. Fontes pagas continuam bloqueadas. Execuções manuais
`fares`/`all` podem usar a reserva, com o mesmo teto de 6 por ciclo e sem ultrapassar
o saldo do provedor nem o teto mensal. `source-check` mantém seus próprios limites
existentes e também conta no teto mensal. `digest` não consulta voos.

Quando existem preços consultados mas nenhuma combinação passa nas regras, o
resumo pode exibir uma única comparação de pesquisa, com preço de cada origem,
total parcial e motivo de rejeição. Essa seção é identificada explicitamente
como **itinerários ainda não recomendados**; não libera conexões fora dos mínimos
nem transforma valores acima do teto em oportunidades. Uma observação indicativa
antiga não pode substituir detalhes mais novos que reprovaram a mesma rota/datas.

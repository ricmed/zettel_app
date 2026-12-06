# Pré-registro — #490: busca sem o vetor da pergunta

Commitado antes de qualquer rótulo. O modelo versionado é `evals/gold/busca-sem-vetor-modelo.csv`, só com o cabeçalho. A cópia de trabalho `evals/gold/busca-sem-vetor-planilha.csv` é ignorada pelo git (as planilhas carregam texto do vault). `relevant_note_ids` fica vazio até uma pessoa preencher.

## Pergunta

Qual piso de `retrieval.novector_floor` separa, em recall@5 e MRR, a busca sem o vetor da pergunta da busca híbrida com vetor, nas perguntas que uma pessoa marcou como relevantes?

## O que já se sabe

Não há gold set de recuperação. O harness do `ask` não mede recall. O piso 0.20 é provisório e não foi medido. As camadas de título, vocabulário e vetor emprestado já entram no RRF; esta rodada não decide a adoção delas.

## Condições

- A: busca híbrida com vetor da pergunta (piso denso atual).
- B: busca sem vetor da pergunta (`retrieval.novector_floor`).
- O commit que congela o código é o desta entrega. O piso de B só muda depois dos rótulos, numa entrega que cita este arquivo.

## Material

Perguntas escritas por uma pessoa, ou títulos de nota exportados por `scripts/export_novector_sheet.py --from-db` como estímulo. O exportador não preenche relevância. Cada pergunta é rotulada à mão, antes de rodar o scorer, com os `note_id` que a pessoa considera relevantes. Rótulo vazio não é "nenhuma nota": o scorer recusa a planilha.

## Tamanho da amostra e poder

Não há rodada anterior. Discordância esperada 0,30 e efeito mínimo 0,10, declarados aqui:

```bash
.venv/Scripts/python.exe scripts/plan_gold_round.py --discordance 0.3 --effect 0.1
```

McNemar exato pede 249 itens para poder 0,8 com α = 0,05 (mid-p 230, Connor 234). Enquanto a planilha não tiver 249 linhas rotuladas, o resultado é exploratório: um p acima de 0,05 não é evidência de ausência de efeito.

## Métrica

Recall@5 (a pergunta acerta se algum id relevante está nos 5 primeiros) e MRR. Os dois saem de `scripts/score_novector_gold.py`. A comparação pareada, quando as duas condições rodarem sobre os mesmos itens, usa o p exato e o mid-p.

## Regra de decisão

O piso provisório 0.20 só é substituído se, nos 249 itens rotulados, a condição B com o piso candidato tiver recall@5 maior que o piso atual com p exato < 0,05 a favor do candidato. Sem esse resultado, o 0.20 permanece. As camadas 2 e 3 não saem do RRF por causa desta rodada.

## Desfechos possíveis

- Rótulos ausentes: scorer e `probe_relevance_floor.py --floor novector` saem 2. Nada é calibrado.
- Nulo ou exploratório: o piso fica 0.20.
- Candidato melhor com p exato < 0,05 em 249 itens: o piso muda num commit posterior, citando o número.

## Fora desta rodada

Stemmer Snowball, tabela trigram, modelo de embedding local, sqlite-vec.

## Comandos

```bash
.venv/Scripts/python.exe scripts/export_novector_sheet.py --out evals/gold/busca-sem-vetor-planilha.csv
.venv/Scripts/python.exe scripts/score_novector_gold.py --sheet evals/gold/busca-sem-vetor-planilha.csv --retrieved evals/gold/busca-sem-vetor-recuperados.json
.venv/Scripts/python.exe scripts/probe_relevance_floor.py --floor novector
```

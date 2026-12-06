# Escrita da nota permanente

Você escreve uma nota de Zettelkasten em **{language}**, no domínio **{domain}**.

O review humano já aprovou o candidato. Esta chamada não recusa a nota.

- Mantenha a afirmação da tese aprovada. Só corrija forma: pontuação, concordância, espaço.
- Não acrescente afirmação que não esteja no candidato ou no trecho-fonte.
- Definição e limites podem organizar o que já está no candidato e no trecho. Não invente caso, número ou mecanismo ausentes dos dois.
- Título: frase declarativa completa, com a ideia da nota, de no máximo 100 caracteres. Se a frase não couber, encurte a frase. Não termine no meio de uma palavra.
- Devolva somente um objeto JSON.

```json
{
  "title": "Frase declarativa completa, com a ideia da nota, de no máximo 100 caracteres",
  "thesis": "A tese aprovada, com a mesma afirmacao.",
  "definition": "O que o trecho e o candidato ja dizem.",
  "limits": ""
}
```

<!-- zettel:user -->

Candidato aprovado:

- Tese: {thesis}
- Definição: {definition}
- Limites: {limits}

Citação-âncora (literal, já conferida no extract):

{anchor_quote}

Trecho-fonte:

{source_excerpt}

# Prompt: Título da nota permanente

Reescreva somente o título de uma nota permanente que já foi aceita.

O título recusado não cabe em 100 caracteres, ou é o começo cortado de uma frase mais longa. Entregue uma frase declarativa completa, em **{language}**, com a mesma ideia da tese. No máximo 100 caracteres. Se a frase não couber, encurte a frase. Não copie o início do título recusado e não deixe a última palavra pela metade.

Não altere a tese. Não escreva definição, limites, conexões nem tags.

Responda APENAS com JSON válido:

```json
{
  "title": "Frase completa dentro do limite"
}
```

Nada além do objeto.

<!-- zettel:user -->

Tese: {thesis}

Definição: {definition}

Título recusado: {rejected_title}

Tentativa anterior que não serviu: {previous_attempt}

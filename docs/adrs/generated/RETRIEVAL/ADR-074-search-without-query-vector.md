# ADR-074: Search without the query vector

**Status:** Accepted
**Date:** 2026-12-06
**Issue:** #489

## Context

Hybrid search embeds the question. Without a network or an embedding key there is no query vector. The note vectors may already be on the machine. The ask harness does not measure recall, so this delivery does not calibrate the floor. It adopts the layers and a provisional floor.

## Decision

Layers that do not need a query vector join the same RRF as the dense search, including when the query vector exists.

- **Title channel.** A BM25 query restricted to `title` is its own RRF list, so a title match weighs more than a body match.
- **Vocabulary.** Terms the acervo already indexes (`topic_index_terms`) add those notes to the RRF with no embedding call. Online, this rank does not bypass the dense floor. ADR-036 still routes a topic-index seed through a real distance when the provider is up.
- **Borrowed vector.** The stored vectors of the best lexical seeds are averaged and queried locally. No provider call.
- **Same note.** `Retriever.similar_to_note` searches with that note's stored vector.
- **Graph.** Unchanged. It still expands seeds that cleared the floor.
- **Query cache.** `query_embeddings` keeps a vector this machine already computed (`remember_query_vector`, or a primed query). A later outage reuses it and stays on the dense floor.
- **No-vector floor.** When the provider is down and there is no cached vector, `retrieval.novector_floor` decides. `min_vector_similarity` is `0.20`, provisional, not inherited from the dense floor. A vocabulary hit may pass it as a lexical match. The gold set in the next delivery calibrates the number. Snowball stemming and an FTS trigram table were not added: those dependencies were not verified.

## Consequences

Ask and the other Retriever callers answer when the embedding call fails, as long as the lexical channels or a cached vector produce a hit. Connect stays strict: an outage with no cached vector still stops the run. The floor number is not a measurement.

## References

* `zettel/retrieval.py`
* `config/config.yaml` (`retrieval.novector_floor`)
* [ADR-003](../INFRA/ADR-003-hybrid-dense-bm25-retrieval.md), [ADR-036](./ADR-036-topic-index-routing-not-representation.md), [ADR-058](../INFRA/ADR-058-chroma-distance-is-cosine.md)

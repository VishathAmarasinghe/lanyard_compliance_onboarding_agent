"""The model server (SPEC-13, architecture sections 7 and 12): the `bge-reranker-v2-m3`
cross-encoder (int8 weights) on CPU, behind one small HTTP endpoint on the internal `core` network.

    POST /v1/rerank  {"query": "...", "documents": ["...", ...]}
      -> {"model": "BAAI/bge-reranker-v2-m3-int8", "scores": [0.93, 0.02, ...]}

Scores are relevance in [0, 1] (the sigmoid of the cross-encoder's logit), in the order sent.
Concurrent requests are scored together in micro-batches, so a burst of searches costs a few
forward passes instead of one per request. The server never reaches the internet: the model is
baked into the image and loaded once at start.
"""

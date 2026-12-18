import torch
import torch.nn.functional as F
from transformers import AutoModel, AutoTokenizer


class EmbeddingModel:
    def __init__(self, model_id, revision):
        self.tokenizer = AutoTokenizer.from_pretrained(model_id, revision=revision)
        self.model = AutoModel.from_pretrained(model_id, revision=revision).eval()
        self.dimension = self.model.config.hidden_size

    @torch.inference_mode()
    def _encode(self, texts: list[str]) -> list[list[float]]:
        batch = self.tokenizer(
            texts, padding=True, truncation=True, max_length=512, return_tensors="pt"
        )
        hidden = self.model(**batch).last_hidden_state
        mask = batch["attention_mask"].unsqueeze(-1)
        pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1)
        return F.normalize(pooled, p=2, dim=1).tolist()

    def embed_query(self, query: str) -> list[float]:
        return self._encode([f"query: {query}"])[0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode([f"passage: {text}" for text in texts])

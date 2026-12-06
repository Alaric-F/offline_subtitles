"""Preserve Qwen's audio attention windows on the portable SDPA runtime."""


def windowed_sdpa(module, query, key, value, attention_mask=None, dropout=0.0, scaling=None, **kwargs):
    import torch
    from torch.nn import functional as F

    boundaries = kwargs['cu_seq_lens_q']
    lengths = (boundaries[1:] - boundaries[:-1]).tolist()
    if query.shape[0] != 1 or sum(lengths) != query.shape[-2] or any(n <= 0 for n in lengths):
        raise ValueError('Unexpected Qwen audio attention window layout')
    maximum = max(lengths)

    def batch(tensor):
        return torch.cat([F.pad(part, (0, 0, 0, maximum - size))
                          for part, size in zip(tensor.split(lengths, dim=-2), lengths)], dim=0)

    mask = torch.arange(maximum, device=query.device)[None, :] < boundaries.diff()[:, None]
    result = F.scaled_dot_product_attention(batch(query), batch(key), batch(value),
        attn_mask=mask[:, None, None, :], dropout_p=dropout, scale=scaling, is_causal=False)
    return torch.cat([part[:, :size, :].transpose(0, 1) for part, size in zip(result, lengths)], dim=0).unsqueeze(0), None


def configure_audio_attention(model):
    from transformers import AttentionInterface

    # The SDK passes FlashAttention's cu_seq_lens to SDPA, which ignores those
    # kwargs. That permits attention across independent audio windows. Batch
    # those same windows explicitly; weights and decoding remain unchanged.
    name = 'offline_subtitles_windowed_sdpa'
    AttentionInterface.register(name, windowed_sdpa)
    for layer in model.thinker.audio_tower.layers:
        layer.self_attn.config._attn_implementation = name

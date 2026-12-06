import pytest

torch = pytest.importorskip('torch')
from subtitle_app.backends.qwen_attention import windowed_sdpa


def test_portable_attention_matches_dense_block_mask_and_isolates_windows():
    generator = torch.Generator().manual_seed(24)
    query, key, value = [torch.randn(1, 3, 7, 8, generator=generator) for _ in range(3)]
    boundaries = torch.tensor([0, 2, 6, 7], dtype=torch.int32)
    mask = torch.zeros(7, 7, dtype=torch.bool)
    for start, end in zip(boundaries[:-1], boundaries[1:]):
        mask[start:end, start:end] = True
    expected = torch.nn.functional.scaled_dot_product_attention(query, key, value, attn_mask=mask, scale=.25)
    actual, _ = windowed_sdpa(None, query, key, value, scaling=.25, cu_seq_lens_q=boundaries)
    torch.testing.assert_close(actual, expected.transpose(1, 2), rtol=1e-5, atol=1e-6)
    other = value.clone()
    other[:, :, 2:] += 100
    changed, _ = windowed_sdpa(None, query, key, other, scaling=.25, cu_seq_lens_q=boundaries)
    torch.testing.assert_close(changed[:, :2], actual[:, :2])
    assert not torch.allclose(changed[:, 2:], actual[:, 2:])

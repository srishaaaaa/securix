import numpy as np
from app.services import face_embedding as fe


def test_cosine_score_mapping_is_monotonic_and_centred():
    assert fe.cosine_to_score(fe.COSINE_THRESHOLD) == 50.0
    assert fe.cosine_to_score(0.8) > 95 and fe.cosine_to_score(0.0) < 15


def test_missing_embedding_returns_none_not_a_match():
    assert fe.match_score(None, np.ones(128)) is None
    assert fe.best_match([b"x"], None) is None


def test_non_image_bytes_give_no_embedding():
    assert fe.embed(b"not an image") is None

"""오프라인 한국어 임베딩: 문자 n-gram TF-IDF + TruncatedSVD(LSA) 256차원.

외부 모델 다운로드 없이 재현 가능하도록 만든 기본 구현이다. 운영에서는 같은 인터페이스(encode)로
Amazon Titan Embeddings, bge-m3 같은 다국어 임베딩 모델로 교체한다.
"""
import pickle

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize


class Embedder:
    def __init__(self, vec, svd):
        self.vec, self.svd = vec, svd

    @classmethod
    def fit(cls, texts, dim=256):
        vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True, min_df=1)
        X = vec.fit_transform(texts)
        svd = TruncatedSVD(n_components=min(dim, X.shape[1] - 1, X.shape[0] - 1), random_state=0).fit(X)
        return cls(vec, svd)

    def encode(self, texts):
        return normalize(self.svd.transform(self.vec.transform(texts))).astype(np.float32)

    def save(self, path):
        pickle.dump(self, open(path, "wb"))

    @staticmethod
    def load(path):
        return pickle.load(open(path, "rb"))

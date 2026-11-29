"""Build data/movielens.db: "people who liked this film also liked…" from MovieLens 32M (GroupLens, University of
Minnesota: 32 million ratings by 200,000 people, free for non-commercial use — https://grouplens.org/datasets/movielens/).

Run with tools/movielens.sh (Docker, numpy / scipy / pandas). Steps:
- a "like" is a rating of 4 or more out of 5 (and at least the person's own average): what they enjoyed, not just saw;
- films with fewer than 150 likes are left out (too little to say anything);
- similarity of film i to film j = likes in common / (likes of i ^ 0.3 × likes of j ^ 0.8), shrunk when few people
  liked both, each person counting less the more films they rated (a heavy rater's likes say less about each film).
  Plain cosine (0.5 / 0.5) sends every film to the films everybody loves (The Dark Knight, Inception, Fight Club for
  WALL·E…); weighing the candidate's own popularity more (0.8) gives Rocky → Rocky II, Rambo, Karate Kid and
  WALL·E → Up, Ratatouille, Inside Out (tested 2026-11-21; 0.2 / 1.0 drifts to obscure films);
- the 80 most similar films of each film are kept, with TMDB and IMDb ids (links.csv).
The API reads it (api/couchside/movielens.py) to cross TMDB's recommendations with real co-liking.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
import zipfile

import numpy as np
import pandas as pd
from scipy import sparse

MIN_LIKES = 150
KEEP = 80
SHRINK = 40.0
ALPHA, BETA = 0.3, 0.8
BLOCK = 1500


def main(zip_path: str, out_path: str) -> None:
    t0 = time.time()
    z = zipfile.ZipFile(zip_path)
    root = next(n for n in z.namelist() if n.endswith("ratings.csv")).rsplit("/", 1)[0]
    with z.open(f"{root}/ratings.csv") as f:
        r = pd.read_csv(f, usecols=[0, 1, 2], dtype={"userId": np.int32, "movieId": np.int32, "rating": np.float32})
    with z.open(f"{root}/links.csv") as f:
        links = pd.read_csv(f, dtype={"movieId": np.int32, "imdbId": "string", "tmdbId": "Int64"})
    print(f"read {len(r):,} ratings in {time.time() - t0:.0f}s", flush=True)

    user_mean = r.groupby("userId")["rating"].transform("mean")
    likes = r[(r["rating"] >= 4.0) & (r["rating"] >= user_mean)][["userId", "movieId"]]
    counts = likes["movieId"].value_counts()
    keep = counts[counts >= MIN_LIKES].index
    likes = likes[likes["movieId"].isin(keep)]
    movie_ids = np.sort(keep.values)
    col = {m: i for i, m in enumerate(movie_ids)}
    users = likes["userId"].values
    _, uidx = np.unique(users, return_inverse=True)
    midx = np.fromiter((col[m] for m in likes["movieId"].values), dtype=np.int32, count=len(likes))
    n_users, n_items = uidx.max() + 1, len(movie_ids)
    per_user = np.bincount(uidx, minlength=n_users).astype(np.float32)
    weight = 1.0 / np.log2(2.0 + per_user)                          # heavy raters weigh less
    x = sparse.csr_matrix((weight[uidx], (uidx, midx)), shape=(n_users, n_items), dtype=np.float32)
    co_x = sparse.csr_matrix((np.ones(len(uidx), dtype=np.float32), (uidx, midx)), shape=(n_users, n_items))
    mass = np.asarray(x.sum(axis=0)).ravel()                        # weighted likes of each film
    xt, co_xt = x.T.tocsr(), co_x.T.tocsr()
    print(f"{len(likes):,} likes, {n_users:,} people, {n_items:,} films ({time.time() - t0:.0f}s)", flush=True)

    rows: list[tuple[int, int, float, int]] = []
    for start in range(0, n_items, BLOCK):
        stop = min(start + BLOCK, n_items)
        dot = (xt[start:stop] @ x).toarray()                         # block × all films
        co = (co_xt[start:stop] @ co_x).toarray()
        sim = dot / np.outer(mass[start:stop] ** ALPHA, mass ** BETA).clip(1e-9) * (co / (co + SHRINK))
        for i in range(stop - start):
            sim[i, start + i] = 0.0
        top = np.argpartition(-sim, KEEP, axis=1)[:, :KEEP]
        for i in range(stop - start):
            order = top[i][np.argsort(-sim[i, top[i]])]
            for rank, j in enumerate(order):
                if sim[i, j] > 0:
                    rows.append((int(movie_ids[start + i]), int(movie_ids[j]), float(sim[i, j]), rank))
        print(f"  {stop:,}/{n_items:,} films ({time.time() - t0:.0f}s)", flush=True)

    tmp = out_path + ".new"
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.executescript("""
        CREATE TABLE films (ml INTEGER PRIMARY KEY, tmdb INTEGER, imdb TEXT, likes INTEGER);
        CREATE TABLE neighbors (ml INTEGER, other INTEGER, sim REAL, rank INTEGER, PRIMARY KEY (ml, rank)) WITHOUT ROWID;
        CREATE TABLE links (tmdb INTEGER PRIMARY KEY, imdb TEXT, ml INTEGER);
    """)
    lk = links.dropna(subset=["tmdbId"])
    lk = lk[~lk["tmdbId"].duplicated(keep="first")]
    db.executemany("INSERT INTO links VALUES (?,?,?)",
                   [(int(t), f"tt{i}", int(m)) for m, i, t in zip(lk["movieId"], lk["imdbId"], lk["tmdbId"])])
    tmdb_of = dict(zip(lk["movieId"].astype(int), lk["tmdbId"].astype(int)))
    imdb_of = dict(zip(links["movieId"].astype(int), "tt" + links["imdbId"].astype(str)))
    db.executemany("INSERT INTO films VALUES (?,?,?,?)",
                   [(int(m), tmdb_of.get(int(m)), imdb_of.get(int(m)), int(counts[m])) for m in movie_ids])
    db.executemany("INSERT INTO neighbors VALUES (?,?,?,?)", rows)
    db.execute("CREATE INDEX films_tmdb ON films(tmdb)")
    db.commit()
    db.close()
    os.replace(tmp, out_path)
    print(f"wrote {out_path}: {n_items:,} films, {len(rows):,} neighbours ({time.time() - t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

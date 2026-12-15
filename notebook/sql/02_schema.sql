SET hnsw.ef_search = 100;

WITH q AS (
  SELECT cv_dense_embedding AS d, cv_sparse_embedding AS s
  FROM cvs
  WHERE id = 1   -- đổi id CV ở đây
),
dense AS (
  SELECT id, row_number() OVER (ORDER BY dist) AS rank
  FROM (
    SELECT id, jd_dense_embedding <=> (SELECT d FROM q) AS dist
    FROM jobs
    ORDER BY dist
    LIMIT 50
  ) x
),
sparse AS (
  SELECT id, row_number() OVER (ORDER BY dist) AS rank
  FROM (
    SELECT id, jd_sparse_embedding <#> (SELECT s FROM q) AS dist
    FROM jobs
    ORDER BY dist
    LIMIT 50
  ) y
)
SELECT j.id, j.title,
       coalesce(1.0 / (60 + dense.rank), 0) +
       coalesce(1.0 / (60 + sparse.rank), 0) AS score
FROM dense
FULL OUTER JOIN sparse USING (id)
JOIN jobs j USING (id)
ORDER BY score DESC
LIMIT 10;
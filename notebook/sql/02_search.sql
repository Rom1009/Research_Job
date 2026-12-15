WITH dense AS (
  SELECT id, row_number() OVER (ORDER BY dist) AS rank
  FROM (
    SELECT id, jd_dense_embedding <=> 
      (SELECT cv_dense_embedding FROM cvs WHERE id = %(cv_id)s) AS dist   -- chỗ 1
    FROM jobs
    ORDER BY dist
    LIMIT 50
  ) d
),
sparse AS (
  SELECT id, row_number() OVER (ORDER BY dist) AS rank
  FROM (
    SELECT id, jd_sparse_embedding <#> 
      (SELECT cv_sparse_embedding FROM cvs WHERE id = %(cv_id)s) AS dist  -- chỗ 2
    FROM jobs
    ORDER BY dist
    LIMIT 50
  ) s
)
SELECT j.id, j.title,
       dense.rank AS dense_rank,
       sparse.rank AS sparse_rank,
       coalesce(1.0 / (60 + dense.rank), 0) +
       coalesce(1.0 / (60 + sparse.rank), 0) AS score
FROM dense
FULL OUTER JOIN sparse USING (id)
JOIN jobs j USING (id)
ORDER BY score DESC
LIMIT 10;
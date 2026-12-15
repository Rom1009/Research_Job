CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS jobs (
	id bigserial PRIMARY KEY, 
	title text NOT NULL,
	jd_dense text,
	jd_dense_embedding vector(1024),
	jd_sparse text,
	jd_sparse_embedding sparsevec(250002)
);

CREATE TABLE IF NOT EXISTS cvs (
	id bigserial PRIMARY KEY,
	cv_dense text,
	cv_dense_embedding vector(1024),
	cv_sparse text,
	cv_sparse_embedding sparsevec(250002)
);

CREATE INDEX IF NOT EXISTS jobs_dense_idx
  ON jobs USING hnsw (jd_dense_embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS jobs_sparse_idx
  ON jobs USING hnsw (jd_sparse_embedding sparsevec_ip_ops);
 

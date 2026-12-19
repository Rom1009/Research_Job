## Thomas Nguyê ̃ n

0901463220 | thomasnguyen10092002@gmail.com | GitHub | LinkedIn | Portfolio

## PROFESSIONAL SUMMARY

AI Engineer with hands-on experience across the AI stack - from computer vision (CNN, landmark detection, ONNX inference) and speech (wav2vec2 fine-tuning) to LLMpowered applications (structured extraction, embedding-based matching). Proficient in Python and PyTorch, with foundational MLOps experience (Docker, CI/CD) and a track record of taking models from prototype to deployed, functional products.

## TECHNICAL SKILLS

- Computer Vision &amp; Deep Learning: PyTorch, OpenCV, Mediapipe, ONNX, CNN/Transformer architectures
- Speech &amp; Audio: wav2vec2 (fine-tuning), WER/CER evaluation
- LLM &amp; Generative AI: LangGraph, Groq/LLM APIs, Structured Output (Pydantic), Embedding-based Retrieval (BAAI/bge-m3, Hugging Face)
- Backend &amp; Infrastructure: Python (FastAPI, Flask), PostgreSQL, Redis, Celery, Docker, Docker Compose, Linux
- MLOps &amp; DevOps: MLflow, DVC, Airflow, Ansible (YAML), GitHub Actions
- Testing &amp; Collaboration: pyATS, pytest, Git, Jira, Bitbucket

## WORK EXPERIENCES

Software Engineer 1 - April 2025 - Present

Terralogic Company, Ho Chi Minh City, Viet Nam

AI R&amp;D Initiative (Speech-to-IPA Product):

- Developed the AI core of an end-to-end Speech-to-IPA pronunciation correction system, awarded Second Prize in a company-wide AI competition
- Fine-tuned a wav2vec2 model on a self-collected dataset of 10,000 audio-text pairs, reaching 1.7% WER and 1.55% CER on a held-out validation set
- Served the model through a Flask backend and Next.js frontend (built by teammates), running local inference at ~1-2 s end-to-end latency in customer demos

Core Infrastructure &amp; Automation (Cisco Enterprise Project):

- Designed and maintained complex Ansible playbooks (YAML) to automate system configuration and functional validation for enterprise-scale Cisco systems
- Integrated automated regression test suites (pyATS, pytest) into Bitbucket CI pipelines with Jira tracking, replacing manual checks and speeding up validation

## AI Engineer Intern - August 2024 - November 2024

## TMA Solution Lab 6, Ho Chi Minh City, Viet Nam

- Developed a sign language recognition model (Australian Sign Language dataset) using CNN1D + Transformer, achieving 94% validation accuracy (validated via F1score, Precision, Recall)
- Preprocessed data with Mediapipe and OpenCV, extracting 543 landmark points and applying Z-score normalization
- Improved model robustness through K-fold cross-validation, Focal Loss, and Affine Data Augmentation
- Deployed the model via a FastAPI service and converted PyTorch models to ONNX for mobile deployment

## PROJECTS

## DevJobCopilot - Jul 2026 - Present

- Engineered a retrieval-based AI matching engine that scores CV-JD fit across 4 dimensions (skills, projects, work experience, education): Groq (Llama-3.3) extracts structured fields into Pydantic-enforced JSON, and BAAI/bge-m3 embeddings with cosine similarity produce the final scores
- Designed distinct preprocessing strategies for JD vs. CV inputs - extracting structured fields to minimize token usage for large JD volumes, while parallelizing CV section-processing (skills, projects, work experience, education) to prioritize low latency and deterministic accuracy
- Iterated scoring architecture from pure LLM-based evaluation to embedding-based cosine similarity between JD and CV vectors, improving scalability and consistency
- Built scalable REST APIs with FastAPI and PostgreSQL, containerized with Docker Compose, and deployed via Render/Vercel/Neon
- Source: Website (https://research-job-zznp.vercel.app/) / Code

## End-to-end MLOps Workflow for Image Error Detection

- Built an end-to-end workflow for detecting errors in images, using MLflow, DVC, Airflow and GitHub Actions

## Email News Agent

- Built an agent with LangGraph that sends news to email

## EDUCATION

Ton Duc Thang University (TDTU) , Ho Chi Minh City, Viet Nam

Bachelor of Computer Science - GPA: 7.3/10 - September 2020 - September 2025

- Coursework: Machine Learning, Computer Vision, Natural Language Processing
- Honors: Second prize for students researching integration with Computer Vision at Ton Duc Thang University (2021 - 2022)

## CERTIFICATIONS

IELTS 5.5 - IDP, September 2024
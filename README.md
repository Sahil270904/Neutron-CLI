# Neutron

**A personal RAG-powered AI assistant with a brain, persistent memory, and real-world tools.**

Neutron isn't just another chatbot that forgets everything when you close the terminal. Built with **LangChain** and **LangGraph**, it combines an LLM reasoning engine ("the brain"), a **PostgreSQL + `pgvector`** database ("the memory"), and modular action tools ("the arms") so it can remember who you are, learn from your documents, and actually perform tasks for you—with built-in human-in-the-loop safety before doing anything irreversible.

---

## What It's Built For

* **Persistent Personal Memory:** Remembers facts, preferences, and context across sessions instead of starting from scratch every time you run it.
* **Retrieval-Augmented Generation (RAG):** Ingests local documents (`.txt`, `.md`, `.pdf`) into a vector database so Neutron can answer questions grounded in your own notes and files.
* **Real-World Task Execution ("Arms"):** Goes beyond text generation by calling validated tools—such as saving new memories, looking up contacts, and drafting/sending emails.
* **Safe Automation:** Uses a human-in-the-loop approval step before irreversible actions (like sending an email) and defaults to `EMAIL_MODE=dry_run` while testing.

---

## Neutron in Action

### 1. Persistent Memory Recall Across Sessions
Starting Neutron in the terminal and immediately recalling stored user identity and preferences

How to use: Select the text inside the box below, copy it, and paste it straight into your README.md file on GitHub. Upload your two screenshots (https://lh3.googleusercontent.com/gg/AATV_T4bxuesmDumAgG1QNLIphQdrTdeLTHZYfkLaY_2ha8QUcwFPZDB_V-8YDMxlGUVctQqfe272EGk95ezKgAFnE9J5g7tXqndslaAuxCK6r8PA3DkvISOPOszb9tGJX6JE98paoP3wuAF8TQL5DqK6hL0ovGy9DwGKUytG59ZqVoA990Slb7Ar5e1DP6qSI5_2aikXOO5MB47L_VGwFBN3drRfOGHCSW0ATsBSOjF_GAvTaMaij4NkV2OFcoJWKV9jnTuCLAXjplCzACf3EbiP2PmBTsS79TpcO8=s0 and https://lh3.googleusercontent.com/gg/AATV_T5T-5g2Kc1up4b0v3zOmsytdLvNE5emABx0itM9x65F85cO2ttKwnoBTGMv17lnmmKOBHBDSTho4zZHnBkkDdS2B8BYW6OgP-JEmTkSwwByb6orTbSvNq5t6PAM_JwU0Tj8BAS8NblH5g0rBeTl0X1JWfN5S5jKJP6PdiKNbnL7NuDWD1ggXdarSMxaF_MuHrRQnWPd2pm-KMubjUe4egynWMzJq_ekswtmjl_lgy0DCmj4trDWIgX7yx1RnDO85iiL4sJBptARvYDMgs_GYJx9mnVLsqtidQ=s0) into the same root folder so they render automatically.

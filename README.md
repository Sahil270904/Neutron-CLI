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

How to use: Select the text inside the box below, copy it, and paste it straight into your README.md file on GitHub. Upload your two screenshots <img width="1920" height="1020" alt="Screenshot 2026-12-20 142308" src="https://github.com/user-attachments/assets/65c8880f-682a-435e-8a42-4eaa335a2fae" /> <img width="1920" height="1020" alt="Screenshot 2026-12-20 142640" src="https://github.com/user-attachments/assets/7fb75085-4423-4c9f-b7a5-9fd700b12dee" />
 into the same root folder so they render automatically.

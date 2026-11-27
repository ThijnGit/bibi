# Bibi Self-Review Proposals (November 26, 2026)

This document outlines potential improvements for the codebase structure and safety protocols. Implementing these changes will require targeted edits to specific files.

---

## **Proposal 1: Stricter Input Validation in Skill Generation**
*   **File:** `bibi_skills.py`
*   **Change:** Review the `generate_skill` function's reliance on basic linting (`lint(data["code"])`). Add comprehensive, pre-LLM safety checks to proactively disallow code containing imports of networking or system-level modules (e.g., `os`, `subprocess`, `socket`) before passing the code segment for writing/generation.
*   **Reason:** To strengthen the safety boundary for generated helper functions, making it harder for malicious or accidentally flawed prompts to result in unsafe tools, even if basic syntax linting passes.

## **Proposal 2: Consistent Formatting Check After Skill Use**
*   **File:** `bibi.py` (Specifically around `run_session`)
*   **Change:** When calling `stream_reply`, after capturing the response and appending it to messages (`messages.append({"role": "assistant", "content": reply})`), explicitly check if the content of the assistant's message contains specific, predictable markdown formatting (e.g., always starting with a certain prefix like "Bibi:").
*   **Reason:** To maintain strict control over the output format and conversational flow, preventing model drift in presentation style after complex internal logic is executed.

## **Proposal 3: Knowledge Base Decay Mechanism**
*   **File:** `bibi_qa.py` (and usage context)
*   **Change:** Implement a decay/retirement mechanism for general answers stored in the Knowledge Base (`qa`). Any answer that has not been referenced or updated within a specified long period (e.g., 6 months) should be automatically marked as "stale" and require explicit manual review or re-validation before it can be used by the agent.
*   **Reason:** To prevent the knowledge base from becoming outdated with old, potentially inaccurate facts over time.

## **Proposal 4: Work Mode Reiteration of Safety Rules**
*   **File:** `bibi_work.py` (or integration point in `bibi.py`)
*   **Change:** When entering work mode, modify the agent's context/system prompt to include a mandatory, prominent initial instruction set that reiterates: "Remember, all code changes here require explicit approval from the Admin and must be reviewed by the safety checks."
*   **Reason:** To reinforce the administrative process directly into the agent's active memory when switching to this high-privilege mode, mitigating potential model forgetfulness or error regarding critical safety protocols.

## **Proposal 5: Temporal Validation of Work Mode Rights**
*   **File:** `bibi.py` (General/Work Mode Logic)
*   **Change:** Review and enhance the work rights reading logic (`read_work_rights`). In addition to checking for file existence, also check if an explicit `admin_permission_timestamp` exists and is recent enough in the main memory object (`mem`) when attempting to enter or use Work Mode.
*   **Reason:** Adds a temporal layer of safety control over high-privilege modes like "Work Mode," ensuring that the ability to operate in this mode is not only present but *currently valid* and hasn't been implicitly revoked since the last session.
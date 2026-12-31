import json
import logging
import os
import re
import time
from typing import Callable, List, Dict, Any, Optional, Tuple
import requests
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from src.config import TommiConfig
from src.diff_parser import (
    parse_unified_diff,
    ParsedDiff,
    filter_diff_for_review,
    format_annotated_diff,
    split_diff_into_batches,
    extract_diff_git_path,
)
from src.rules_loader import load_all_rules, LoadedRules
from src.models_resolver import resolve_candidate_models, resolve_model_name
from src.repo_tools import WorkspaceInspector
from src.thinking import build_thinking_config, downgrade_thinking_level

logger = logging.getLogger("tommi.reviewer")


class ReviewCommentItem(BaseModel):
    path: str = Field(description="The exact relative file path of the file being reviewed (matching the b/ path in diff).")
    line: int = Field(description="The exact line number in the NEW version of the file (RIGHT side of diff) where the issue occurs. Read this directly from the line prefix in the annotated diff.")
    severity: str = Field(default="WARNING", description="Severity of the issue: CRITICAL, WARNING, or SUGGESTION.")
    target_code: Optional[str] = Field(default=None, description="The exact single line of code or distinctive snippet from the diff being targeted.")
    body: str = Field(description="The review comment explaining the issue and how to resolve it.")
    actionable: bool = Field(default=True, description="Set to false if while reviewing or drafting you realize there is no genuine issue or that the code is intentional/valid.")


class VerificationVerdictItem(BaseModel):
    index: int = Field(description="The 0-based index of the draft comment under review.")
    keep: bool = Field(description="True if the comment is valid, rule-compliant, accurate, and actionable; False to discard.")
    reason: str = Field(description="Concise explanation of the verdict.")


def _filter_diff_to_files(raw_diff: str, target_files: set[str]) -> str:
    """Returns only the unified diff chunks corresponding to `target_files`."""
    if not raw_diff or not target_files:
        return ""
    chunks: List[str] = []
    current: List[str] = []
    include = False
    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            if current and include:
                chunks.append("\n".join(current))
            current = [line]
            dest = extract_diff_git_path(line)
            include = bool(dest and dest in target_files)
        else:
            current.append(line)
    if current and include:
        chunks.append("\n".join(current))
    return "\n".join(chunks)


def extract_retry_delay(error: Exception) -> Optional[float]:
    """
    Extracts recommended retryDelay (in seconds) from a Google GenAI / API error if present.
    Checks structured error details and regex matches in string representation.
    """
    try:
        for attr in ("details", "error", "args"):
            val = getattr(error, attr, None)
            candidates_to_check = [val] if not isinstance(val, (list, tuple)) else list(val)
            for item in candidates_to_check:
                if isinstance(item, dict):
                    details = item.get("details", [])
                    if isinstance(details, list):
                        for d in details:
                            if isinstance(d, dict) and "retryDelay" in d:
                                delay_str = str(d["retryDelay"]).rstrip("s")
                                return float(delay_str)
                    if "retryDelay" in item:
                        delay_str = str(item["retryDelay"]).rstrip("s")
                        return float(delay_str)
    except Exception:
        pass

    err_text = str(error)
    m = re.search(r"['\"]?retryDelay['\"]?\s*:\s*['\"]?([\d\.]+)s?['\"]?", err_text, re.IGNORECASE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass

    m2 = re.search(r"retry (?:in|after) ([\d\.]+)\s*s", err_text, re.IGNORECASE)
    if m2:
        try:
            return float(m2.group(1))
        except ValueError:
            pass

    return None


class TommiReviewer:
    def __init__(self, config: TommiConfig, auth_token: Optional[str] = None, workspace_dir: Optional[str] = None):
        self.config = config
        self.auth_token = auth_token or config.github_token
        self.client = genai.Client(
            api_key=config.get_key_for_operation("review"),
            http_options=types.HttpOptions(timeout=90_000)
        )
        self.inspector = WorkspaceInspector(workspace_dir=workspace_dir)
        self.unreviewed_files: List[str] = []

    def fetch_pr_diff(self, pr_url: str) -> str:
        """
        Fetches the raw unified diff of the PR using GitHub API.

        Falls back to assembling the diff from the paginated /pulls/{n}/files endpoint
        when GitHub returns HTTP 406 (diff too large, exceeds 20 000 lines).
        """
        headers = {
            "Accept": "application/vnd.github.v3.diff",
        }
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"

        resp = requests.get(pr_url, headers=headers, timeout=60)
        if resp.status_code == 200:
            return resp.text

        if resp.status_code == 406:
            # Diff too large for the single-endpoint response — assemble from file patches.
            logger.warning(
                f"PR diff endpoint returned 406 (diff too large). "
                f"Falling back to paginated /files endpoint to assemble diff..."
            )
            return self._fetch_pr_diff_from_files(pr_url)

        raise RuntimeError(f"Failed to fetch PR diff (HTTP {resp.status_code}): {resp.text}")

    def _fetch_pr_diff_from_files(self, pr_url: str) -> str:
        """
        Assembles a unified-diff-compatible string by collecting the `patch` field
        from each file returned by the paginated GET /pulls/{n}/files endpoint.

        GitHub paginates at 30 files per page (max 100 with ?per_page=100).
        Files without a `patch` (e.g. binary files or files too large to patch) are skipped.
        """
        json_headers = {
            "Accept": "application/vnd.github.v3+json",
        }
        if self.auth_token:
            json_headers["Authorization"] = f"Bearer {self.auth_token}"

        # The files endpoint is at the same base URL + /files
        files_url = pr_url.rstrip("/") + "/files"
        diff_chunks: List[str] = []
        page = 1

        while page <= 100:
            resp = requests.get(files_url, headers=json_headers, params={"per_page": 100, "page": page}, timeout=60)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Failed to fetch PR files page {page} (HTTP {resp.status_code}): {resp.text}"
                )

            file_entries = resp.json()
            if not file_entries:
                break  # No more pages

            for entry in file_entries:
                filename = entry.get("filename", "")
                previous_filename = entry.get("previous_filename", filename)
                patch = entry.get("patch")  # May be absent for binary / oversized files
                status = entry.get("status", "modified")  # added, removed, modified, renamed

                if not patch:
                    # Binary or per-file-too-large — no reviewable content
                    continue

                # Reconstruct a minimal diff header so parse_unified_diff can handle it
                if status == "renamed":
                    header = f"diff --git a/{previous_filename} b/{filename}\n"
                    header += f"--- a/{previous_filename}\n"
                else:
                    header = f"diff --git a/{filename} b/{filename}\n"
                    if status == "added":
                        header += f"--- /dev/null\n"
                    else:
                        header += f"--- a/{filename}\n"

                header += f"+++ b/{filename}\n"
                diff_chunks.append(header + patch)

            # If fewer than 100 results came back, we've hit the last page
            if len(file_entries) < 100:
                break

            page += 1

        assembled = "\n".join(diff_chunks)
        logger.info(
            f"Assembled diff from {len(diff_chunks)} file patch(es) via paginated /files endpoint "
            f"({len(assembled)} chars total)."
        )
        return assembled


    def _parse_and_repair_json(self, raw_text: str) -> List[Dict[str, Any]]:
        """
        Parses JSON response text from Gemini, handling markdown code fences,
        embedded JSON in prose, and gracefully salvaging truncated JSON arrays.
        """
        if not raw_text or not raw_text.strip():
            return []

        text = raw_text.strip()

        def _normalize_comment_item(item: Any) -> Any:
            if not isinstance(item, dict):
                return item
            # If the model separated suggestion into its own key (e.g. "suggestion" or "```suggestion")
            for k in ("suggestion", "```suggestion", "suggested_code"):
                if k in item and item[k]:
                    sugg_val = str(item[k]).strip()
                    body_val = str(item.get("body", "")).strip()
                    if "```suggestion" not in body_val:
                        if not sugg_val.startswith("```suggestion"):
                            sugg_val = f"```suggestion\n{sugg_val}\n```"
                        item["body"] = f"{body_val}\n\n{sugg_val}".strip()
                    item.pop(k, None)

            # Ensure any unclosed suggestion block in body is closed
            if "body" in item and isinstance(item["body"], str):
                body_str = item["body"]
                if "```suggestion" in body_str and body_str.count("```") % 2 != 0:
                    item["body"] = body_str.rstrip() + "\n```"

            return item

        def _extract_comments(data: Any) -> Optional[List[Dict[str, Any]]]:
            if isinstance(data, list):
                if not data or all(isinstance(item, dict) for item in data):
                    return [_normalize_comment_item(item) for item in data]
            elif isinstance(data, dict):
                for key in ("comments", "reviews", "review_comments", "items", "data"):
                    val = data.get(key)
                    if isinstance(val, list) and (not val or all(isinstance(item, dict) for item in val)):
                        return [_normalize_comment_item(item) for item in val]
                if "path" in data and "line" in data:
                    return [_normalize_comment_item(data)]
                for val in data.values():
                    if isinstance(val, list) and val and all(isinstance(item, dict) for item in val):
                        return [_normalize_comment_item(item) for item in val]
                return [_normalize_comment_item(data)]
            return None

        def _try_parse(candidate: str) -> Optional[List[Dict[str, Any]]]:
            if not candidate or not candidate.strip():
                return None
            try:
                return _extract_comments(json.loads(candidate.strip(), strict=False))
            except Exception:
                return None

        def _sanitize_malformed_suggestions(s: str) -> str:
            if "```suggestion" not in s:
                return s
            # Repair malformed colon-assignment syntax:
            # "body": "...\n\n```suggestion": "...\n```" -> "body": "...\n\n```suggestion\n...\n```"
            pattern = re.compile(r'```suggestion(?:\\[rn]|\r|\n)*"?\s*:\s*(?:\\[rn]|\r|\n)*"?')
            return pattern.sub(r'```suggestion\\n', s)

        # 1. Direct JSON parse
        parsed = _try_parse(text)
        if parsed is not None:
            return parsed

        # 1b. Direct JSON parse on sanitized text
        sanitized_text = _sanitize_malformed_suggestions(text)
        if sanitized_text != text:
            parsed = _try_parse(sanitized_text)
            if parsed is not None:
                return parsed

        # 2. Extract from markdown code fences ```json ... ``` or ``` ... ```
        for match in re.finditer(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", text, re.DOTALL):
            block = match.group(1)
            parsed = _try_parse(block)
            if parsed is not None:
                return parsed
            sanitized_block = _sanitize_malformed_suggestions(block)
            if sanitized_block != block:
                parsed = _try_parse(sanitized_block)
                if parsed is not None:
                    return parsed

        # 3. Strip outer markdown fences if present
        clean_text = text
        if "```json" in clean_text:
            clean_text = clean_text.split("```json", 1)[1]
        elif "```" in clean_text:
            clean_text = clean_text.split("```", 1)[1]
        if "```" in clean_text:
            clean_text = clean_text.rsplit("```", 1)[0]
        clean_text = clean_text.strip()

        base_candidates = [clean_text, text] if clean_text != text else [text]
        candidates = []
        for cand in base_candidates:
            if cand not in candidates:
                candidates.append(cand)
            sanitized_cand = _sanitize_malformed_suggestions(cand)
            if sanitized_cand not in candidates:
                candidates.append(sanitized_cand)

        decoder = json.JSONDecoder(strict=False)

        # 4. Use raw_decode at every potential JSON array start
        for cand in candidates:
            array_starts = [m.start() for m in re.finditer(r"\[\s*(?:\{|\])", cand)]
            if not array_starts and "[" in cand:
                array_starts = [cand.find("[")]

            for start_idx in array_starts:
                try:
                    obj, _ = decoder.raw_decode(cand, idx=start_idx)
                    extracted = _extract_comments(obj)
                    if extracted is not None:
                        return extracted
                except Exception:
                    pass

        # 5. Use raw_decode at every potential JSON object start
        for cand in candidates:
            object_starts = [m.start() for m in re.finditer(r"\{\s*\"(?:comments|reviews|review_comments|items|data|path)\"", cand)]
            if not object_starts and "{" in cand:
                object_starts = [cand.find("{")]

            for start_idx in object_starts:
                try:
                    obj, _ = decoder.raw_decode(cand, idx=start_idx)
                    extracted = _extract_comments(obj)
                    if extracted is not None:
                        return extracted
                except Exception:
                    pass

        # 6. Fallback bracket matching: test closing brackets after start_idx in reverse
        for cand in candidates:
            array_starts = [m.start() for m in re.finditer(r"\[\s*(?:\{|\])", cand)]
            if not array_starts and "[" in cand:
                array_starts = [cand.find("[")]

            for start_idx in array_starts:
                bracket_positions = [i for i, char in enumerate(cand) if char == ']' and i > start_idx]
                for end_idx in reversed(bracket_positions):
                    parsed = _try_parse(cand[start_idx:end_idx + 1])
                    if parsed is not None:
                        return parsed

        # 7. Salvage truncated JSON array (e.g. if token limit cut off the last item)
        for cand in candidates:
            array_starts = [m.start() for m in re.finditer(r"\[\s*\{", cand)]
            if not array_starts and "[" in cand:
                array_starts = [cand.find("[")]

            for start_idx in array_starts:
                brace_positions = [i for i, char in enumerate(cand) if char == '}' and i > start_idx]
                for last_brace in reversed(brace_positions):
                    salvaged = _try_parse(cand[start_idx:last_brace + 1].strip() + "]")
                    if salvaged:
                        logger.warning(
                            f"AI review JSON was truncated mid-generation. Successfully salvaged {len(salvaged)} completed review comment(s)."
                        )
                        return salvaged

        # 8. If all parsing/salvage attempts fail, log preview and raise RuntimeError
        logger.warning(f"Unparseable AI response text (first 2000 chars):\n{text[:2000]}")
        raise RuntimeError(f"Unable to parse AI review JSON response: {text[:200]}...")

    def _extract_response_text(self, response: Any) -> str:
        """
        Extracts review output text from Gemini response, prioritizing non-thought text parts
        and checking for token exhaustion.
        """
        if not response:
            return ""

        candidate = response.candidates[0] if (hasattr(response, "candidates") and response.candidates) else None
        if not candidate:
            return response.text.strip() if hasattr(response, "text") and response.text else ""

        finish_reason = getattr(candidate, "finish_reason", None)
        if finish_reason and "MAX_TOKENS" in str(finish_reason).upper():
            logger.warning("Gemini generation hit MAX_TOKENS limit; output may be truncated.")

        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) if content else None
        if parts:
            text_parts = []
            for part in parts:
                is_thought = bool(getattr(part, "thought", False))
                p_text = getattr(part, "text", None)
                if isinstance(p_text, str) and p_text and not is_thought:
                    text_parts.append(p_text)
            if text_parts:
                return "".join(text_parts).strip()

        return response.text.strip() if hasattr(response, "text") and response.text else ""

    def _execute_review_generation(
        self,
        model_name: str,
        prompt: str,
        enable_tools: bool = True,
        *,
        system_instruction: Optional[str] = None,
        response_schema: Any = None,
        thinking_level: Optional[str] = None,
    ) -> str:
        """
        Executes review generation against Gemini, executing tool calls when Gemini needs
        to inspect workspace files or trace definitions.
        """
        tool_map = self.inspector.get_tool_callables()
        tools_list = list(tool_map.values()) if enable_tools else None

        contents = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
        max_tool_turns = 3
        active_level: Optional[str] = thinking_level if thinking_level is not None else getattr(self.config, "thinking_level", "high")
        effective_schema = response_schema if response_schema is not None else list[ReviewCommentItem]

        for turn in range(max_tool_turns):
            gen_config = types.GenerateContentConfig(
                temperature=0.15,
                max_output_tokens=65536,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            )
            if system_instruction:
                gen_config.system_instruction = system_instruction
            thinking_cfg = build_thinking_config(active_level)
            if thinking_cfg is not None:
                gen_config.thinking_config = thinking_cfg

            if tools_list:
                gen_config.tools = tools_list
            else:
                gen_config.response_mime_type = "application/json"
                gen_config.response_schema = effective_schema

            try:
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=gen_config,
                )
            except Exception as gen_err:
                response = None
                err_str = str(gen_err).lower()
                if getattr(gen_config, "thinking_config", None) and ("thinking" in err_str or "thought" in err_str):
                    logger.info(f"Model '{model_name}' rejected thinking_level='{active_level}'. Retrying without thinking_config...")
                    active_level = None
                    gen_config.thinking_config = None
                    try:
                        response = self.client.models.generate_content(
                            model=model_name,
                            contents=contents,
                            config=gen_config,
                        )
                    except Exception as thinking_retry_err:
                        gen_err = thinking_retry_err
                        err_str = str(gen_err).lower()

                if response is None and gen_config.response_schema and ("schema" in err_str or "unsupported" in err_str):
                    logger.info(f"Model '{model_name}' does not support response_schema. Retrying without response_schema...")
                    gen_config.response_schema = None
                    try:
                        response = self.client.models.generate_content(
                            model=model_name,
                            contents=contents,
                            config=gen_config,
                        )
                    except Exception as schema_retry_err:
                        gen_err = schema_retry_err

                if response is None:
                    raise gen_err

            # Check if Gemini returned function calls
            raw_fcs = getattr(response, "function_calls", None)
            function_calls = []
            if raw_fcs:
                try:
                    for fc in raw_fcs:
                        fc_name = getattr(fc, "name", None)
                        if isinstance(fc_name, str) and fc_name in tool_map:
                            function_calls.append(fc)
                except Exception:
                    pass

            if not function_calls and response and hasattr(response, "candidates") and response.candidates:
                candidate = response.candidates[0]
                if candidate and hasattr(candidate, "content") and candidate.content and hasattr(candidate.content, "parts"):
                    for p in (candidate.content.parts or []):
                        fc = getattr(p, "function_call", None)
                        fc_name = getattr(fc, "name", None)
                        if isinstance(fc_name, str) and fc_name in tool_map:
                            function_calls.append(fc)

            if not function_calls:
                # No more tool calls, return text
                return self._extract_response_text(response)

            # Execute tool calls
            tool_response_parts = []
            for fc in function_calls:
                fn_name = getattr(fc, "name", "")
                fn_args = getattr(fc, "args", {}) or {}
                if isinstance(fn_args, dict):
                    call_kwargs = fn_args
                elif hasattr(fn_args, "items"):
                    call_kwargs = dict(fn_args.items())
                else:
                    call_kwargs = {}

                logger.info(f"T.O.M.M.I. workspace tool call: {fn_name}({call_kwargs})")
                tool_fn = tool_map.get(fn_name)
                if tool_fn:
                    try:
                        result = str(tool_fn(**call_kwargs))
                    except Exception as err:
                        result = f"Error executing {fn_name}: {err}"
                else:
                    result = f"Tool '{fn_name}' not found."

                tool_response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": result}
                    )
                )

            # Append model candidate and tool response to conversation history
            if response.candidates and response.candidates[0].content:
                contents.append(response.candidates[0].content)
            else:
                contents.append(types.Content(role="model", parts=[types.Part.from_function_call(name=fc.name, args=getattr(fc, "args", {})) for fc in function_calls]))

            contents.append(types.Content(role="user", parts=tool_response_parts))
            time.sleep(1)

        # If tool budget reached, make one final generation turn without tools to synthesize review
        logger.info("Tool budget reached. Requesting final review synthesis...")
        final_config = types.GenerateContentConfig(
            temperature=0.15,
            max_output_tokens=65536,
            response_mime_type="application/json",
            response_schema=effective_schema,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        if system_instruction:
            final_config.system_instruction = system_instruction
        final_thinking_cfg = build_thinking_config(active_level)
        if final_thinking_cfg is not None:
            final_config.thinking_config = final_thinking_cfg

        max_synthesis_attempts = 2
        final_response = None
        for synth_attempt in range(max_synthesis_attempts):
            try:
                final_response = self.client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=final_config,
                )
                break
            except Exception as gen_err:
                final_response = None
                err_str = str(gen_err).lower()
                if getattr(final_config, "thinking_config", None) and ("thinking" in err_str or "thought" in err_str):
                    logger.info(f"Model '{model_name}' does not support thinking_config on final turn. Retrying without thinking_config...")
                    final_config.thinking_config = None
                    try:
                        final_response = self.client.models.generate_content(
                            model=model_name,
                            contents=contents,
                            config=final_config,
                        )
                        break
                    except Exception as final_thinking_retry_err:
                        gen_err = final_thinking_retry_err
                        err_str = str(gen_err).lower()

                if final_response is None and final_config.response_schema and ("schema" in err_str or "unsupported" in err_str):
                    logger.info(f"Model '{model_name}' does not support response_schema on final turn. Retrying without response_schema...")
                    final_config.response_schema = None
                    try:
                        final_response = self.client.models.generate_content(
                            model=model_name,
                            contents=contents,
                            config=final_config,
                        )
                        break
                    except Exception as final_schema_retry_err:
                        gen_err = final_schema_retry_err
                        err_str = str(gen_err).lower()

                is_transient = "429" in err_str or "quota" in err_str or "503" in err_str or "high demand" in err_str or "unavailable" in err_str
                if final_response is None and is_transient and synth_attempt < max_synthesis_attempts - 1:
                    delay = extract_retry_delay(gen_err)
                    wait_sec = (delay + 1) if (delay is not None and delay <= 15) else 6.0
                    logger.warning(
                        f"Final review synthesis turn encountered transient rate limit / demand on '{model_name}': {gen_err}. "
                        f"Backing off for {wait_sec:.1f}s to preserve gathered tool context and retry synthesis..."
                    )
                    time.sleep(wait_sec)
                    continue

                if final_response is None:
                    raise gen_err
        return self._extract_response_text(final_response)

    def _review_batch(
        self,
        batch_diff: str,
        batch_parsed_diff: ParsedDiff,
        b_idx: int,
        total_batches: int,
        pr_title: str,
        pr_body: str,
        rules: LoadedRules,
        candidate_models: List[str],
        model_cooldowns: Dict[str, float],
        preferred_model: Optional[str],
        enable_tools: bool = False,
        max_attempts_per_model: int = 2,
        deadline: Optional[float] = None,
        cooldown_callback: Optional[Callable[[str, float], None]] = None,
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str], bool, bool, Optional[Exception]]:
        batch_annotated_diff = format_annotated_diff(batch_diff)
        batch_info = (b_idx + 1, total_batches) if total_batches > 1 else None
        batch_files = list(batch_parsed_diff.files.keys()) if batch_parsed_diff and batch_parsed_diff.files else None
        filtered_rules = rules.format_for_prompt(file_paths=batch_files)
        review_system_instruction = (
            "You are Thomas Glasser (@thomasglasser), an expert Minecraft/NeoForge mod developer, architect, and strict code reviewer.\n"
            "You are reviewing a Pull Request in one of your repositories.\n\n"
            f"### YOUR CODE STANDARDS & EXPECTATIONS:\n{filtered_rules}"
        )
        batch_prompt = self._build_review_prompt(
            pr_title,
            pr_body,
            batch_annotated_diff,
            rules,
            parsed_diff=batch_parsed_diff,
            enable_tools=enable_tools,
            batch_info=batch_info,
            include_rules=False,
        )

        # Organize candidate models respecting active cooldowns
        now = time.time()
        available_models = [m for m in candidate_models if model_cooldowns.get(m, 0) <= now]
        cooling_models = [m for m in candidate_models if model_cooldowns.get(m, 0) > now]
        cooling_models.sort(key=lambda m: model_cooldowns[m])

        if preferred_model and preferred_model in available_models:
            pref_idx = candidate_models.index(preferred_model) if preferred_model in candidate_models else 999
            top_idx = candidate_models.index(available_models[0]) if available_models[0] in candidate_models else 999
            if pref_idx <= top_idx:
                available_models.remove(preferred_model)
                available_models.insert(0, preferred_model)

        # If all models are cooling down, wait for the earliest one if within 45s and time budget allows
        if not available_models and cooling_models:
            earliest_model = cooling_models[0]
            wait_sec = model_cooldowns[earliest_model] - now
            remaining = (deadline - time.monotonic()) if deadline is not None else None
            if 0 < wait_sec <= 45 and (remaining is None or remaining > wait_sec + 25):
                logger.info(
                    f"All candidate models are on cooldown. Waiting {wait_sec:.1f}s for '{earliest_model}' to cool down..."
                )
                if cooldown_callback:
                    try:
                        cooldown_callback(earliest_model, wait_sec)
                    except Exception:
                        pass
                time.sleep(wait_sec + 1)
                available_models.append(earliest_model)
                cooling_models = cooling_models[1:]

        models_to_try = available_models + cooling_models
        batch_comments = None
        succeeded_model = None
        encountered_429 = False
        encountered_503 = False
        last_error = None

        for i, model_name in enumerate(models_to_try):
            if deadline is not None and (deadline - time.monotonic()) < 15:
                logger.warning("Review time budget nearly exhausted; stopping model failover for current batch.")
                break

            logger.info(f"Running Gemini review with model '{model_name}'...")
            model_succeeded = False
            max_attempts = max(1, max_attempts_per_model)
            current_level: Optional[str] = getattr(self.config, "thinking_level", "high")

            for attempt in range(max_attempts):
                if deadline is not None and (deadline - time.monotonic()) < 15:
                    break

                # Only use tools on attempt 0 if explicitly enabled; retry attempt always disables tools
                use_tools = enable_tools if attempt == 0 else False
                try:
                    raw_json = self._execute_review_generation(
                        model_name,
                        batch_prompt,
                        enable_tools=use_tools,
                        system_instruction=review_system_instruction,
                        response_schema=list[ReviewCommentItem],
                        thinking_level=current_level,
                    )
                    batch_comments = self._parse_and_repair_json(raw_json)
                    model_succeeded = True
                    succeeded_model = model_name
                    model_cooldowns.pop(model_name, None)
                    break
                except Exception as e:
                    error_str = str(e).lower()
                    last_error = e
                    is_timeout = (
                        "504" in error_str
                        or "deadline_exceeded" in error_str
                        or "deadline expired" in error_str
                        or "timed out" in error_str
                        or "timeout" in error_str
                    )
                    is_503 = (
                        is_timeout
                        or "503" in error_str
                        or "high demand" in error_str
                        or "unavailable" in error_str
                        or "overloaded" in error_str
                    )
                    is_429 = "429" in error_str or "quota" in error_str or "exhausted" in error_str or "resourceexhausted" in error_str or "rate limit" in error_str or "too many requests" in error_str

                    if is_503:
                        encountered_503 = True
                    if is_429:
                        encountered_429 = True

                    if is_timeout:
                        model_cooldowns[model_name] = time.time() + 30
                        next_level = downgrade_thinking_level(current_level)
                        if i < len(models_to_try) - 1:
                            logger.warning(
                                f"Model '{model_name}' timed out (504 / deadline exceeded): {e}. "
                                f"Marking model on short cooldown and failing over immediately..."
                            )
                            break
                        elif attempt < max_attempts - 1 and (deadline is None or (deadline - time.monotonic()) > 95):
                            if next_level:
                                logger.warning(
                                    f"Model '{model_name}' timed out at thinking_level='{current_level}'. "
                                    f"Downgrading to '{next_level}' and retrying..."
                                )
                                current_level = next_level
                            else:
                                logger.warning(
                                    f"Model '{model_name}' timed out (504 / deadline exceeded): {e}. "
                                    f"Retrying once after brief pause..."
                                )
                            time.sleep(2)
                            continue
                        else:
                            logger.warning(f"Model '{model_name}' timed out (504 / deadline exceeded): {e}")
                            break
                    elif is_503 or is_429:
                        retry_delay = extract_retry_delay(e)
                        if retry_delay is not None and retry_delay <= 15:
                            backoff_sec = retry_delay + 1
                            if attempt < max_attempts - 1 and (deadline is None or (deadline - time.monotonic()) > backoff_sec + 20):
                                logger.warning(
                                    f"Model '{model_name}' encountered {'high demand (503)' if is_503 else 'rate limit (429)'}: {e}. "
                                    f"Backing off for {backoff_sec:.1f}s before retrying..."
                                )
                                time.sleep(backoff_sec)
                                continue
                            else:
                                model_cooldowns[model_name] = time.time() + max(backoff_sec, 15)
                                logger.warning(f"Model '{model_name}' exhausted retries on {'503 high demand' if is_503 else '429 rate limit'}: {e}")
                                break
                        elif retry_delay is not None and retry_delay > 15:
                            model_cooldowns[model_name] = time.time() + retry_delay
                            logger.warning(
                                f"Model '{model_name}' encountered {'high demand (503)' if is_503 else 'rate limit (429)'}: {e}. "
                                f"Recommended retryDelay of {retry_delay:.1f}s exceeds short backoff. Marking model on cooldown and failing over immediately..."
                            )
                            break
                        else:
                            if attempt < max_attempts - 1 and (deadline is None or (deadline - time.monotonic()) > 25):
                                backoff_sec = 5
                                logger.warning(
                                    f"Model '{model_name}' encountered {'high demand (503)' if is_503 else 'rate limit (429)'}: {e}. "
                                    f"Backing off for {backoff_sec}s before retrying..."
                                )
                                time.sleep(backoff_sec)
                                continue
                            else:
                                model_cooldowns[model_name] = time.time() + 60
                                logger.warning(f"Model '{model_name}' exhausted retries on {'503 high demand' if is_503 else '429 rate limit'}: {e}")
                                break
                    else:
                        logger.warning(f"Generation or JSON parsing failed with model '{model_name}': {e}")
                        if attempt < max_attempts - 1 and (deadline is None or (deadline - time.monotonic()) > 20):
                            time.sleep(1)
                            continue
                        break

            if model_succeeded and batch_comments is not None:
                break
            elif i < len(models_to_try) - 1:
                if deadline is not None and (deadline - time.monotonic()) < 15:
                    break
                if encountered_429 or encountered_503:
                    time.sleep(1)
                logger.info(f"Failing over to next candidate model '{models_to_try[i + 1]}'...")

        return batch_comments, succeeded_model, encountered_429, encountered_503, last_error

    @staticmethod
    def _emit_progress(
        progress_callback: Optional[Callable[[Dict[str, Any]], None]],
        *,
        phase: str,
        detail: str,
        progress_ratio: float,
        review_start: float,
        eta_seconds: Optional[float] = None,
        model: Optional[str] = None,
        force: bool = False,
    ) -> None:
        if not progress_callback:
            return
        try:
            progress_callback({
                "phase": phase,
                "detail": detail,
                "model": model,
                "progress_ratio": progress_ratio,
                "elapsed_seconds": max(0.0, time.monotonic() - review_start),
                "eta_seconds": eta_seconds,
                "force": force,
            })
        except Exception as e:
            logger.debug(f"Progress callback ignored error: {e}")

    def review_pr(
        self,
        pr_title: str,
        pr_body: str,
        pr_url: str,
        enable_tools: Optional[bool] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Executes code review analysis on the pull request with transient error retry,
        automatic diff batching for large PRs, model candidate failover, and a second retry pass for any failed batches.
        """
        if enable_tools is None:
            enable_tools = getattr(self.config, "enable_tools", False)

        logger.info(f"Fetching PR #{self.config.pr_number} diff...")
        diff_text = self.fetch_pr_diff(pr_url)
        return self.review_diff(
            diff_text=diff_text,
            title=pr_title,
            description=pr_body,
            enable_tools=enable_tools,
            progress_callback=progress_callback,
        )

    def review_diff(
        self,
        diff_text: str,
        title: str = "Code Review",
        description: str = "",
        enable_tools: Optional[bool] = None,
        repo_workspace_dir: Optional[str] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Executes code review analysis on unified diff text with transient error retry,
        automatic diff batching for large diffs, model candidate failover, and a second retry pass.
        """
        if enable_tools is None:
            enable_tools = getattr(self.config, "enable_tools", False)

        filtered_diff = filter_diff_for_review(diff_text)
        if not filtered_diff.strip():
            logger.info("Diff contains no reviewable code files. Nothing to review.")
            self.unreviewed_files = []
            return []

        parsed_diff = parse_unified_diff(filtered_diff)
        target_ws = repo_workspace_dir or getattr(self.inspector, "workspace_dir", None)
        rules = load_all_rules(repo_workspace_dir=target_ws)
        candidate_models = resolve_candidate_models(self.client, self.config.model_name)

        diff_batches = split_diff_into_batches(filtered_diff, max_files_per_batch=10, max_chars_per_batch=50_000)
        batch_parsed_list = [parse_unified_diff(b) for b in diff_batches]
        logger.info(f"Loaded rules ({len(rules.base_rules)} base modules, {len(rules.local_rules)} local files).")
        if len(diff_batches) > 1:
            logger.info(f"Diff is large ({len(parsed_diff.files)} files, {len(filtered_diff)} chars). Split into {len(diff_batches)} review batches to maintain high attention and prevent quota exhaustion.")

        review_start = time.monotonic()
        max_review_seconds = getattr(self.config, "max_review_seconds", 660)
        deadline = (
            review_start + max_review_seconds
            if isinstance(max_review_seconds, (int, float)) and max_review_seconds > 0
            else None
        )

        report_progress = progress_callback if len(diff_batches) > 1 else None
        batch_char_counts = [len(b) for b in diff_batches]
        total_chars = max(1, sum(batch_char_counts))
        processed_chars = 0
        has_verification = bool(getattr(self.config, "enable_secondary_validation", True))
        pass1_weight = 0.90 if has_verification else 1.0
        verification_reserve = 20.0 if has_verification else 0.0

        def _cap_eta(raw_eta: float) -> float:
            if deadline is not None:
                return min(raw_eta, max(0.0, deadline - time.monotonic()))
            return raw_eta

        all_comments_data = []
        preferred_model = None
        self.unreviewed_files = []
        successful_batches_count = 0
        model_cooldowns: Dict[str, float] = {}
        last_encountered_429 = False
        last_encountered_503 = False
        last_error = None
        failed_batches: List[Tuple[int, str, ParsedDiff]] = []

        consecutive_all_model_failures = 0
        stopped_pass_1_on_budget = False

        # === PASS 1: Sequential review across all diff batches ===
        for b_idx, batch_diff in enumerate(diff_batches):
            if b_idx > 0 and deadline is not None and (deadline - time.monotonic()) < 60:
                logger.warning(
                    "Approaching review time budget; stopping Pass 1 early to preserve partial review findings."
                )
                stopped_pass_1_on_budget = True
                for rem_idx in range(b_idx, len(diff_batches)):
                    self.unreviewed_files.extend(list(batch_parsed_list[rem_idx].files.keys()))
                break

            if len(diff_batches) > 1:
                logger.info(f"--- Reviewing PR diff batch {b_idx + 1}/{len(diff_batches)} ({len(batch_diff)} chars) ---")

            batch_parsed_diff = batch_parsed_list[b_idx]
            elapsed_now = max(0.0, time.monotonic() - review_start)
            remaining_chars = total_chars - processed_chars
            if processed_chars > 0 and elapsed_now > 0:
                est_eta = _cap_eta((elapsed_now / processed_chars) * remaining_chars + verification_reserve)
            else:
                est_eta = _cap_eta(max(15.0, total_chars / 2000.0) + verification_reserve)

            active_model = preferred_model or (candidate_models[0] if candidate_models else None)
            batch_ratio = (processed_chars / total_chars) * pass1_weight
            self._emit_progress(
                report_progress,
                phase="Pass 1",
                detail=f"Batch {b_idx + 1}/{len(diff_batches)} ({len(batch_parsed_diff.files)} files, {len(batch_diff):,} chars)",
                progress_ratio=batch_ratio,
                review_start=review_start,
                eta_seconds=est_eta,
                model=active_model,
            )

            def _on_cooldown(cool_model: str, wait_sec: float, *, _ratio: float = batch_ratio, _idx: int = b_idx) -> None:
                self._emit_progress(
                    report_progress,
                    phase="Cooldown",
                    detail=f"Waiting {wait_sec:.0f}s for `{cool_model}` before Batch {_idx + 1}/{len(diff_batches)}",
                    progress_ratio=_ratio,
                    review_start=review_start,
                    eta_seconds=_cap_eta(est_eta + wait_sec),
                    model=cool_model,
                    force=True,
                )

            comments, succ_model, is_429, is_503, err = self._review_batch(
                batch_diff=batch_diff,
                batch_parsed_diff=batch_parsed_diff,
                b_idx=b_idx,
                total_batches=len(diff_batches),
                pr_title=title,
                pr_body=description,
                rules=rules,
                candidate_models=candidate_models,
                model_cooldowns=model_cooldowns,
                preferred_model=preferred_model,
                enable_tools=enable_tools,
                deadline=deadline,
                cooldown_callback=_on_cooldown if report_progress else None,
            )
            processed_chars += batch_char_counts[b_idx]

            if is_429:
                last_encountered_429 = True
            if is_503:
                last_encountered_503 = True
            if err:
                last_error = err

            if comments is not None:
                successful_batches_count += 1
                preferred_model = succ_model
                all_comments_data.extend(comments)
                consecutive_all_model_failures = 0
            else:
                consecutive_all_model_failures += 1

                # Early exit if the very first batch fails across all candidate models:
                # The API is completely unavailable or quota is exhausted before starting.
                if b_idx == 0:
                    logger.warning(
                        "Batch 1 failed across all candidate models. "
                        "Aborting review immediately to prevent long timeouts and quota exhaustion."
                    )
                    if is_429 or last_encountered_429:
                        raise QuotaExceededException("T.O.M.M.I. has run out of AI API quota / rate limit. Please try again later.")
                    elif is_503 or last_encountered_503:
                        raise HighDemandException("T.O.M.M.I. is currently experiencing high demand. Please try again in a few moments.")
                    elif err or last_error:
                        raise RuntimeError(f"Failed to generate or parse AI review response on Batch 1: {err or last_error}")
                    raise RuntimeError("Failed to obtain response from Gemini API on Batch 1.")

                failed_batches.append((b_idx, batch_diff, batch_parsed_diff))

                # If 2 consecutive batches fail across all candidate models mid-review,
                # the API is experiencing a persistent outage. Stop Pass 1 and return partial findings.
                if consecutive_all_model_failures >= 2 and successful_batches_count > 0:
                    logger.warning(
                        f"Encountered {consecutive_all_model_failures} consecutive batch failures across all candidate models. "
                        f"Aborting remaining batches early to return partial review findings."
                    )
                    for _, _, f_parsed in failed_batches:
                        self.unreviewed_files.extend(list(f_parsed.files.keys()))
                    failed_batches.clear()
                    for rem_idx in range(b_idx + 1, len(diff_batches)):
                        self.unreviewed_files.extend(list(batch_parsed_list[rem_idx].files.keys()))
                    break

            if b_idx < len(diff_batches) - 1:
                if deadline is not None and (deadline - time.monotonic()) < 65:
                    continue
                time.sleep(3)

        # === PASS 2: Rerun any failed batches after cooldown ===
        if failed_batches:
            can_run_pass_2 = (
                not stopped_pass_1_on_budget
                and successful_batches_count > 0
                and consecutive_all_model_failures < 2
                and (deadline is None or (deadline - time.monotonic()) >= 120)
            )
            if not can_run_pass_2:
                if successful_batches_count > 0:
                    logger.info(
                        f"Skipping Pass 2 for {len(failed_batches)} failed batch(es) due to time budget; preserving partial review findings."
                    )
                for _, _, f_parsed in failed_batches:
                    self.unreviewed_files.extend(list(f_parsed.files.keys()))
                failed_batches.clear()
            else:
                logger.info(
                    f"Pass 1 completed with {len(failed_batches)} failed batch(es). "
                    f"Attempting second pass to achieve full review coverage..."
                )
                # Check if any model cooldowns are active; wait if the earliest will expire within 30s
                now = time.time()
                cooling = [model_cooldowns[m] for m in candidate_models if model_cooldowns.get(m, 0) > now]
                if cooling:
                    min_wait = min(cooling) - now
                    if 0 < min_wait <= 30 and (deadline is None or (deadline - time.monotonic()) > min_wait + 90):
                        logger.info(f"Waiting {min_wait:.1f}s for candidate model cooldown to expire before retry pass...")
                        time.sleep(min_wait + 1)
                    else:
                        time.sleep(3)
                else:
                    time.sleep(3)

                for p2_i, (b_idx, batch_diff, batch_parsed_diff) in enumerate(failed_batches):
                    if deadline is not None and (deadline - time.monotonic()) < 75:
                        logger.warning("Approaching review time budget during Pass 2; preserving partial review findings.")
                        for _, _, rem_p in failed_batches[p2_i:]:
                            self.unreviewed_files.extend(list(rem_p.files.keys()))
                        break

                    logger.info(f"--- Retrying failed PR diff batch {b_idx + 1}/{len(diff_batches)} (Pass 2) ---")
                    elapsed_now = max(0.0, time.monotonic() - review_start)
                    avg_batch_sec = elapsed_now / max(1, len(diff_batches))
                    p2_eta = _cap_eta(avg_batch_sec * (len(failed_batches) - p2_i) + verification_reserve)
                    p2_ratio = pass1_weight * (0.85 + 0.15 * (p2_i / max(1, len(failed_batches))))
                    self._emit_progress(
                        report_progress,
                        phase="Pass 2",
                        detail=f"Retrying Batch {b_idx + 1}/{len(diff_batches)} ({p2_i + 1}/{len(failed_batches)} failed)",
                        progress_ratio=p2_ratio,
                        review_start=review_start,
                        eta_seconds=p2_eta,
                        model=preferred_model or (candidate_models[0] if candidate_models else None),
                        force=True,
                    )
                    comments, succ_model, is_429, is_503, err = self._review_batch(
                        batch_diff=batch_diff,
                        batch_parsed_diff=batch_parsed_diff,
                        b_idx=b_idx,
                        total_batches=len(diff_batches),
                        pr_title=title,
                        pr_body=description,
                        rules=rules,
                        candidate_models=candidate_models,
                        model_cooldowns=model_cooldowns,
                        preferred_model=preferred_model,
                        enable_tools=False,
                        max_attempts_per_model=1,
                        deadline=deadline,
                    )

                    if is_429:
                        last_encountered_429 = True
                    if is_503:
                        last_encountered_503 = True
                    if err:
                        last_error = err

                    if comments is not None:
                        successful_batches_count += 1
                        preferred_model = succ_model
                        all_comments_data.extend(comments)
                        logger.info(f"Retry pass succeeded for batch {b_idx + 1}! Recovered {len(comments)} comment(s).")
                    else:
                        batch_files = list(batch_parsed_diff.files.keys())
                        logger.warning(
                            f"Batch {b_idx + 1}/{len(diff_batches)} failed on retry pass ({len(batch_files)} files skipped: {batch_files})."
                        )
                        self.unreviewed_files.extend(batch_files)

                        # Circuit Breaker on Pass 2: If a batch fails on retry pass across all candidate models,
                        # mark remaining retry batches as unreviewed and break immediately to avoid repeated 30-50s cooldowns.
                        for _, _, rem_p in failed_batches[p2_i + 1:]:
                            self.unreviewed_files.extend(list(rem_p.files.keys()))
                        logger.warning("Breaking out of Pass 2 early to prevent excessive timeouts on exhausted models.")
                        break

                    if p2_i < len(failed_batches) - 1:
                        time.sleep(2)

        # Deduplicate unreviewed file paths while preserving order
        self.unreviewed_files = list(dict.fromkeys(self.unreviewed_files))

        if successful_batches_count == 0:
            if last_encountered_429:
                raise QuotaExceededException("T.O.M.M.I. has run out of AI API quota / rate limit. Please try again later.")
            elif last_encountered_503:
                raise HighDemandException("T.O.M.M.I. is currently experiencing high demand. Please try again in a few moments.")
            elif last_error:
                raise RuntimeError(f"Failed to generate or parse AI review response: {last_error}") from last_error
            raise RuntimeError("Failed to obtain response from Gemini API.")

        # Validate, adjust line numbers, and sort by severity priority
        validated_comments = self._validate_comments(all_comments_data, parsed_diff)

        if validated_comments and has_verification and (deadline is None or (deadline - time.monotonic()) >= 30):
            self._emit_progress(
                report_progress,
                phase="Final Verification",
                detail=f"Auditing {len(validated_comments)} candidate comment(s) against rules",
                progress_ratio=0.92,
                review_start=review_start,
                eta_seconds=_cap_eta(20.0),
                model=preferred_model or (candidate_models[0] if candidate_models else None),
                force=True,
            )

        # Secondary final verification pass: LLM audits each candidate comment against rules and code context before posting
        verified_comments = self._verify_candidate_comments(
            validated_comments,
            rules=rules,
            parsed_diff=parsed_diff,
            preferred_model=preferred_model,
            candidate_models=candidate_models,
            deadline=deadline,
            model_cooldowns=model_cooldowns,
        )
        return verified_comments

    def _build_review_prompt(
        self,
        pr_title: str,
        pr_body: str,
        diff_text: str,
        rules: LoadedRules,
        parsed_diff: Optional[ParsedDiff] = None,
        enable_tools: bool = False,
        batch_info: Optional[tuple[int, int]] = None,
        include_rules: bool = True,
    ) -> str:
        rules_section = ""
        if include_rules:
            batch_files = list(parsed_diff.files.keys()) if parsed_diff and parsed_diff.files else None
            formatted_rules = rules.format_for_prompt(file_paths=batch_files)
            rules_section = (
                "You are Thomas Glasser (@thomasglasser), an expert Minecraft/NeoForge mod developer, architect, and strict code reviewer.\n"
                "You are reviewing a Pull Request in one of your repositories.\n\n"
                f"### YOUR CODE STANDARDS & EXPECTATIONS:\n{formatted_rules}\n\n"
            )

        full_files_context = []
        total_context_chars = 0
        max_context_chars = 45_000
        if parsed_diff and parsed_diff.files:
            for file_path, lines_set in list(parsed_diff.files.items())[:10]:
                content = self.inspector.get_hunk_context(file_path, changed_lines=list(lines_set), padding=50)
                if not content.startswith("Error:"):
                    if full_files_context and total_context_chars + len(content) > max_context_chars:
                        continue
                    full_files_context.append(content)
                    total_context_chars += len(content)

        full_files_section = ""
        if full_files_context:
            full_files_section = "### MODIFIED FILES SURROUNDING SOURCE CODE (from checked-out repository):\n" + "\n\n".join(full_files_context) + "\n\n"

        batch_header = ""
        if batch_info:
            curr_b, total_b = batch_info
            batch_header = f"\n- **Review Batch**: Part {curr_b} of {total_b} (focus specifically on the files in this batch diff)"

        tools_section = ""
        if enable_tools:
            tools_section = """### REPOSITORY CODE TRACING INSTRUCTIONS & TOOLS:
You have access to workspace inspection tools (`read_file`, `search_codebase`, `find_files`, `get_symbol_definition`) to search, trace, and read files in the repository workspace.
- **Surrounding Context Already Provided**: The surrounding source code for all modified files is already provided above in the 'MODIFIED FILES SURROUNDING SOURCE CODE' section. Do NOT make redundant tool calls to re-read files already shown above.
- **Trace External Contracts**: If code in the PR calls external methods, data attachments, helpers, or classes across the codebase whose declarations are not in the diff or surrounding code, use tools (`get_symbol_definition` or `search_codebase`) to check their definitions.
- **Never Guess Return Types & Contracts**: Do NOT assume a method returns null, is a simple getter, or does not instantiate data (e.g. `get()` methods often act as `getOrCreate` in Minecraft mods). Look up the method definition first!
- **Verify Units**: Verify whether time values, cooldowns, or durations use ticks (via `SharedConstants.TICKS_PER_SECOND`) or other units in the referenced classes.

"""

        return f"""{rules_section}### PULL REQUEST INFORMATION:
- **Title**: {pr_title}
- **Description**: {pr_body or '(No description provided)'}{batch_header}

{full_files_section}### PULL REQUEST DIFF (Annotated with target line numbers on left):
```diff
{diff_text}
```

{tools_section}### REVIEW PRIORITIZATION & SEVERITY TRIAGE:
Evaluate every file and changed line thoroughly across the entire diff. Prioritize issues according to this hierarchy:
1. **CRITICAL**:
   - Functional bugs, logic flaws, broken math, or incorrect state mutations.
   - Client/Server side safety violations (e.g. referencing client-only classes from common code, dedicated server crashes).
   - Severe performance regressions (e.g. object allocations in `tick()` or per-frame methods, missing `BlockPos.Mutable`, unthrottled loops).
   - Concurrency bugs, race conditions, or state corruption.
2. **WARNING**:
   - Architectural and contract violations (e.g. missing `Holder<T>` wrappers, hardcoded blocks/items instead of tags, improper lifecycle cleanup).
   - Improper API / collection usage (e.g. standard `ArrayList` instead of FastUtil, streams in hot paths).
   - Missing null checks or safety guards where nullability is ambiguous.
3. **SUGGESTION**:
   - Minor code style, naming conventions (abbreviations, non-descriptive variable names), American English spelling and grammar issues (in identifiers, comments, and Javadocs), class layout ordering, dead code, single-use variables needing inlining, or javadoc formatting.

### INSTRUCTIONS & SUGGESTION FORMAT:
1. Review the entire diff thoroughly and comprehensively. Do NOT artificially limit or truncate the number of comments—report ALL genuine violations, bugs, side-safety issues, performance regressions, and style breaches found across all modified files and hunks.
2. ALWAYS prioritize reporting critical bugs, side-safety crashes, and performance issues before reporting cosmetic style/naming nitpicks.
3. **Trust Compiler & Build Verification**: All PRs are verified to compile and build cleanly via Gradle prior to review. NEVER claim there are compilation errors, syntax errors, duplicate method/field definitions, or missing types that the Java compiler would reject. If you think a method is defined twice, you are misreading a method invocation (e.g. inside an `if` condition) or an overload. Do NOT flag compiler errors.
4. **Verify Full Method Scope for Variables**: NEVER report a parameter or variable as unused unless you have traced the entire method body and confirmed it is completely unreferenced. Check event postings (`NeoForge.EVENT_BUS.post(...)`), constructor arguments, method calls, lambda closures, and return values before alleging an unused parameter.
5. **Verify Full Class Scope for Methods & Fields**: Surrounding source code for all modified files is provided above in the 'MODIFIED FILES SURROUNDING SOURCE CODE' section. NEVER claim a method, field, helper, or override is unused, never called, or missing without checking the entire class. If a method is called by another method in the class, overrides an interface/parent method, acts as a factory, or listens to events (e.g. `@SubscribeEvent`), it is actively used.
6. **Verify Method Return Types & Contracts Before Warning**: NEVER assume or guess that a method or context object returns a generic base class (e.g. assuming a method named `.level()` returns base `Level` rather than `ServerLevel`), returns `null`, or causes a `NullPointerException` on chained calls (e.g. `.level().getServer()`, `.get(key).foo()`) without verifying the actual method signature and contract from its class declaration. In particular, container, data attachment, and manager methods named `get(key)` frequently implement `getOrCreate` semantics (e.g. via `computeIfAbsent`) and never return null. If you cannot verify the contract or return type from the available code context or tools, do NOT assume it is nullable or a base type; assume the API contract is intentional, type-safe, and valid. Do NOT post speculative NullPointerException warnings or type-mismatch warnings for method calls on objects whose return types or contracts are not declared in the diff or surrounding code.
7. **Verify Control Flow & Mutual Exclusivity Before Suggesting Variable Extraction**: NEVER recommend extracting an accessor or method call (e.g. `getDirectSlots()`, `getMainHandItem()`) into a local variable unless multiple calls actually execute sequentially within the same execution path. Trace control flow carefully: if calls are separated by early returns (e.g. `return false;`, `return true;`), breaks, or reside in separate `if`/`else` branches, at most one call can ever execute per invocation. Extracting a shared variable across mutually exclusive branches saves zero calls, wastes allocations, and forces eager initialization. Do NOT flag mutually exclusive calls as repeated or redundant.
8. Be concise, direct, and instructional in your comments. Point out what is wrong and exactly how to fix it according to your rules.
9. **1-Click GitHub Suggestions & JSON Embedding**: When suggesting an exact code replacement for a specific line, format the replacement inside a GitHub markdown suggestion block INSIDE the single "body" string:
   "body": "Explanation of the issue and why it needs fixing.\\n\\n```suggestion\\nexact replacement code\\n```"
   CRITICAL JSON SYNTAX RULE: The entire review comment (including any ```suggestion ... ``` markdown code block) MUST be enclosed within the single "body" string. NEVER output ```suggestion as a JSON property key, and NEVER put a colon or quotes like ```suggestion": " or ```suggestion: ".
10. **Self-Dismissal Protocol ("Changed Mind / No Issue")**:
   If while drafting a comment you realize there is actually no genuine issue (e.g. you notice parameter shadowing, intentional fallback, or that a rule does not apply):
   - Conclude the comment body with `[DISMISSED]` (e.g., `...So this is mandatory! [DISMISSED]`), or set `"actionable": false`.
   - The review engine will automatically recognize that you changed your mind and will discard the comment so it does not pollute the review!
   - If all candidate issues turn out to be non-issues, return an empty array `[]`.
11. Return your comments as a strict JSON array of objects, ordered from highest priority/severity to lowest priority/severity (`CRITICAL` first, then `WARNING`, then `SUGGESTION`).
12. Each object must have:
   - `path`: The exact relative file path of the file being reviewed (matching the `b/` path in diff).
   - `line`: The exact line number in the NEW version of the file (RIGHT side of diff) where the issue occurs. **CRITICAL**: Read the line number directly from the line prefix in the annotated diff (e.g. `  189: + ...` or `  190:   ...`). Do NOT count or estimate line numbers.
   - `target_code`: The exact line or distinctive snippet of code from the diff that this comment targets.
   - `severity`: One of `"CRITICAL"`, `"WARNING"`, or `"SUGGESTION"`.
   - `body`: Your review comment (or conclude with `[DISMISSED]` if you changed your mind).
   - `actionable`: Boolean (`true` by default, or `false` if dismissed as a non-issue).
13. If there are no issues found, return an empty array `[]`.
14. Return ONLY the raw JSON array starting with '[' and ending with ']'. Do NOT include conversational preamble, explanations, or markdown discussion outside the JSON.
"""

    def _align_suggestion_indentation(self, body: str, path: str, line: int, parsed_diff: ParsedDiff) -> str:
        """
        Ensures that code inside ```suggestion ... ``` matches the leading indentation
        of the target line in the diff.
        """
        target_indent = parsed_diff.get_line_indent(path, line)
        if not target_indent:
            return body

        pattern = re.compile(r"```suggestion\r?\n(.*?)\r?\n```", re.DOTALL)

        def _replace_block(match: re.Match) -> str:
            raw_code = match.group(1)
            lines = raw_code.splitlines()
            if not lines:
                return match.group(0)

            non_empty = [l for l in lines if l.strip()]
            if not non_empty:
                return match.group(0)

            min_sugg_indent = min(len(l) - len(l.lstrip()) for l in non_empty)
            if min_sugg_indent >= len(target_indent):
                return match.group(0)

            missing_indent = target_indent[min_sugg_indent:]
            indented_lines = [(missing_indent + l if l.strip() else "") for l in lines]
            return f"```suggestion\n{chr(10).join(indented_lines)}\n```"

        return pattern.sub(_replace_block, body)

    def _get_code_language(self, path: str) -> str:
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        return {
            "java": "java",
            "py": "python",
            "kt": "kotlin",
            "ts": "typescript",
            "js": "javascript",
            "rs": "rust",
            "cpp": "cpp",
            "c": "c",
            "cs": "csharp",
            "go": "go",
            "json": "json",
            "gradle": "groovy",
        }.get(ext, "java")

    def _is_code_similar(self, a: str, b: str) -> bool:
        ca = a.strip()
        cb = b.strip()
        if not ca or not cb:
            return False
        if ca == cb:
            return True
        if ca in cb or cb in ca:
            return True
        bare_a = ca.rstrip(";{}(),.").strip()
        bare_b = cb.rstrip(";{}(),.").strip()
        if len(bare_a) >= 5 and len(bare_b) >= 5:
            if bare_a == bare_b or bare_a in bare_b or bare_b in bare_a:
                return True
        # Token overlap check for statements
        words_a = set(re.findall(r"[A-Za-z0-9_]{3,}", ca))
        words_b = set(re.findall(r"[A-Za-z0-9_]{3,}", cb))
        common_words = words_a.intersection(words_b)
        common_words -= {
            "public", "private", "protected", "static", "final", "void", "return",
            "this", "null", "true", "false", "new", "class", "interface"
        }
        return len(common_words) >= 1

    def _is_suggestion_safe(
        self,
        body: str,
        path: str,
        line: int,
        target_code: Optional[str],
        parsed_diff: ParsedDiff,
        was_snapped: bool,
        is_valid_line: bool,
    ) -> bool:
        if not is_valid_line:
            return False

        if "```suggestion" not in body:
            return True

        if path not in parsed_diff.line_contents or line not in parsed_diff.line_contents[path]:
            return False

        target_line_content = parsed_diff.line_contents[path][line].strip()
        if not target_line_content:
            return False

        # If snapped by proximity across lines, only allow suggestion if target_code actually matches the snapped line
        if was_snapped:
            if target_code and self._is_code_similar(target_code, target_line_content):
                return True
            return False

        # Structural brackets / empty lines should not be overwritten by multi-line code suggestions
        sugg_match = re.search(r"```suggestion\r?\n(.*?)\r?\n```", body, re.DOTALL)
        if sugg_match:
            sugg_code = sugg_match.group(1).strip()
            if target_line_content in ("}", "{", ");", "};") and sugg_code not in ("}", "{", ");", "};"):
                return False

            # Reject suggestions that strip 'this.' and produce self-referential calls (e.g. holder.is(holder) when target was this.holder.is(holder))
            self_calls = re.findall(r"\b([A-Za-z0-9_]+)\.[A-Za-z0-9_]+\(\s*\1\s*\)", sugg_code)
            for var_name in self_calls:
                if f"this.{var_name}" in target_line_content:
                    return False

        # If the AI specified target_code, verify that the line at `line` actually resembles it
        if target_code:
            return self._is_code_similar(target_code, target_line_content)

        # If no target_code was specified, check similarity with suggestion lines
        sugg_match = re.search(r"```suggestion\r?\n(.*?)\r?\n```", body, re.DOTALL)
        if sugg_match:
            sugg_code = sugg_match.group(1).strip()
            first_sugg_line = next((l.strip() for l in sugg_code.splitlines() if l.strip()), "")
            if first_sugg_line:
                return self._is_code_similar(first_sugg_line, target_line_content)

        return True

    def _is_actionable_comment(self, body: str, item: Optional[Dict[str, Any]] = None) -> bool:
        """
        Validates that a comment actually proposes an actionable change and does not
        retract itself (e.g. concluding '[DISMISSED]', '[NO_ISSUE]', 'No issue', or actionable=false).
        """
        if item is not None and not item.get("actionable", True):
            return False

        clean = body.strip().rstrip(".! \t\r\n").lower()
        if not clean:
            return False

        # Explicit dismissal markers anywhere or at end
        if clean.endswith("[dismissed]") or clean.endswith("[no_issue]") or clean.endswith("[discard]"):
            return False
        if "[dismissed]" in clean or "[no_issue]" in clean or "[discard]" in clean:
            return False

        # Check ending of comment (where retractions typically appear)
        last_sentence = clean.splitlines()[-1].strip() if clean.splitlines() else clean
        retraction_endings = [
            "no issue",
            "no issues",
            "no issue here",
            "no issues here",
            "no action needed",
            "no action required",
            "no changes needed",
            "no change needed",
            "no further changes needed",
            "never mind",
            "nevermind",
            "just noting",
            "all good",
            "looks good",
            "this is fine",
            "this is acceptable",
            "this is correct",
            "this is valid",
            "fine as is",
            "correct as is",
            "acceptable as is",
        ]
        for end in retraction_endings:
            if last_sentence.endswith(end):
                return False

        # Substring / pattern check for self-retraction phrases
        retraction_patterns = [
            r"\bso\s+(?:this\.?|it)\s+is\s+mandatory(?: here)?[\.!]\s*no issue",
            r"\bwait,?\s+the\s+parameter\s+shadows\b.*?no issue",
            r"\bno action (?:is )?needed\b",
            r"\bno changes? (?:are |is )?needed\b",
            r"\bno further changes? (?:are |is )?needed\b",
            r"\bno issue(?:s)? (?:found|detected)\b",
            r"\bactually,?\s+(?:this is|it is|it's)\s+(?:fine|acceptable|correct|valid)\b",
        ]
        for pat in retraction_patterns:
            if re.search(pat, clean, re.IGNORECASE):
                return False

        return True

    def _verify_candidate_comments(
        self,
        candidate_comments: List[Dict[str, Any]],
        rules: LoadedRules,
        parsed_diff: Optional[ParsedDiff],
        preferred_model: Optional[str] = None,
        candidate_models: Optional[List[str]] = None,
        deadline: Optional[float] = None,
        model_cooldowns: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Secondary final validation pass: The AI audits its own candidate review comments against
        the repository rules, diff, and surrounding source code before posting. Filters out false
        positives, hallucinations, and rule contradictions cleanly without hardcoded heuristics.
        """
        if not candidate_comments:
            return []

        if not getattr(self.config, "enable_secondary_validation", True):
            return candidate_comments

        if deadline is not None and (deadline - time.monotonic()) < 30:
            logger.warning("Review time budget nearly exhausted; skipping secondary verification pass to preserve candidate comments.")
            return candidate_comments

        logger.info(f"Running secondary final verification pass on {len(candidate_comments)} candidate comment(s)...")

        # Format candidates cleanly with index
        comments_for_audit = [
            {
                "index": i,
                "path": c.get("path"),
                "line": c.get("line"),
                "severity": c.get("severity"),
                "body": c.get("body"),
            }
            for i, c in enumerate(candidate_comments)
        ]
        formatted_candidates = json.dumps(comments_for_audit, indent=2)

        # Gather surrounding context only for files that actually have candidate comments
        touched_files = {c.get("path") for c in candidate_comments if c.get("path")}
        context_chunks = []
        if getattr(self, "inspector", None):
            for f in sorted(touched_files):
                lines = [c.get("line") for c in candidate_comments if c.get("path") == f and c.get("line")]
                ctx = self.inspector.get_hunk_context(f, changed_lines=lines, padding=60)
                if not ctx.startswith("Error:"):
                    context_chunks.append(ctx)

        if context_chunks:
            code_context = "\n\n".join(context_chunks)
        elif parsed_diff and parsed_diff.raw_diff:
            filtered_raw = _filter_diff_to_files(parsed_diff.raw_diff, touched_files)
            code_context = filtered_raw if filtered_raw else parsed_diff.raw_diff
        else:
            code_context = ""

        formatted_rules = rules.format_for_prompt(file_paths=touched_files)
        audit_system_instruction = (
            "You are Thomas Glasser (@thomasglasser), performing a strict, rigorous final quality audit "
            "of draft code review comments before posting to the Pull Request.\n\n"
            f"### REPOSITORY RULES & EXPECTATIONS:\n{formatted_rules}"
        )

        audit_prompt = f"""### CODE CONTEXT (Files with draft comments):
{code_context}

### DRAFT COMMENTS UNDER REVIEW:
{formatted_candidates}

### VERIFICATION INSTRUCTIONS:
Rigorously review EACH draft comment above against the repository rules and the code context.
Your goal is to ensure 100% precision: eliminate false positives, hallucinations, rule contradictions, and bad advice!

For every draft comment, evaluate:
1. Rule Compliance: Does the comment strictly adhere to the repository rules defined above? Reject comments that contradict any repository rule, architectural pattern, or code style standard.
2. Bug & Type Safety: Would following the advice break compilation, break type safety or covariance, or introduce bugs or regressions?
3. Factual Accuracy: Does the code context actually support the comment's claims?
4. Genuine Actionability: Is this a genuine defect or concrete improvement? Reject pedantic nitpicks, invalid advice, or non-actionable observations.
5. Verified Return Types & Nullability: Did the reviewer guess or assume the return type or nullability contract of a method, getter, or context object (such as assuming `.level()` returns base `Level` rather than `ServerLevel`, or assuming a `get(...)` method returns null rather than acting as `getOrCreate`)? If the return type and nullability contract are not explicitly verified in the provided code context, REJECT the comment (`keep: false`). Speculative NullPointerException or side-safety warnings based on unverified method contracts or return types are strictly forbidden.
6. Control Flow & Mutually Exclusive Branches: Did the draft comment claim a method or accessor is called repeatedly or redundantly, or recommend extracting it into a local variable, when the calls reside in mutually exclusive branches (e.g. separated by an early `return`, `break`, or in separate `if`/`else` paths)? If at most one call can ever execute at runtime, REJECT the comment (`keep: false`).

For each comment, output a decision object:
- "index": The index of the draft comment (0, 1, 2, ...).
- "keep": true if the comment is completely valid, accurate, and should be posted; false if it is a false positive or flawed suggestion that should be discarded.
- "reason": Concise explanation of your verdict.

Return ONLY a strict JSON array of objects, starting with '[' and ending with ']'.
"""

        all_candidates: List[str] = []
        if preferred_model:
            all_candidates.append(preferred_model)
        if candidate_models:
            for m in candidate_models:
                if m not in all_candidates:
                    all_candidates.append(m)
        if not all_candidates:
            all_candidates = ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"]

        now = time.time()
        cooldowns = model_cooldowns or {}
        ready = [m for m in all_candidates if cooldowns.get(m, 0) <= now]
        cooling = sorted(
            (m for m in all_candidates if cooldowns.get(m, 0) > now),
            key=lambda m: cooldowns[m],
        )
        models_to_try = ready + cooling

        raw_verdicts = None
        for model in models_to_try:
            if deadline is not None and (deadline - time.monotonic()) < 25:
                logger.warning("Review time budget nearly exhausted; stopping secondary verification attempts.")
                break

            max_attempts = 1 if (deadline is not None and (deadline - time.monotonic()) < 120) else 2
            current_level: Optional[str] = getattr(self.config, "thinking_level", "high")
            for attempt in range(max_attempts):
                if deadline is not None and (deadline - time.monotonic()) < 20:
                    break

                try:
                    raw_json = self._execute_review_generation(
                        model,
                        audit_prompt,
                        enable_tools=False,
                        system_instruction=audit_system_instruction,
                        response_schema=list[VerificationVerdictItem],
                        thinking_level=current_level,
                    )
                    raw_verdicts = self._parse_and_repair_json(raw_json)
                    if isinstance(raw_verdicts, list):
                        break
                except Exception as e:
                    error_str = str(e).lower()
                    is_timeout = (
                        "504" in error_str
                        or "deadline_exceeded" in error_str
                        or "deadline expired" in error_str
                        or "timed out" in error_str
                        or "timeout" in error_str
                    )
                    if is_timeout:
                        next_level = downgrade_thinking_level(current_level)
                        if model == models_to_try[-1] and next_level and attempt < max_attempts - 1:
                            logger.warning(f"Secondary verification timed out on '{model}' at thinking_level='{current_level}'. Downgrading to '{next_level}'...")
                            current_level = next_level
                            continue
                        logger.warning(f"Secondary verification pass timed out with model '{model}': {e}")
                        break

                    is_transient = (
                        "503" in error_str
                        or "high demand" in error_str
                        or "unavailable" in error_str
                        or "overloaded" in error_str
                        or "429" in error_str
                        or "quota" in error_str
                        or "exhausted" in error_str
                        or "resourceexhausted" in error_str
                    )
                    if is_transient and attempt < max_attempts - 1:
                        retry_delay = extract_retry_delay(e)
                        backoff = (retry_delay + 1) if (retry_delay is not None and retry_delay <= 15) else 5.0
                        if deadline is not None and (deadline - time.monotonic()) < backoff + 20:
                            logger.warning(f"Insufficient time budget for secondary verification backoff on '{model}'; failing over.")
                            break
                        logger.warning(
                            f"Secondary verification pass on '{model}' encountered transient demand/rate limit: {e}. "
                            f"Backing off for {backoff:.1f}s before retrying..."
                        )
                        time.sleep(backoff)
                        continue
                    logger.warning(f"Secondary verification pass failed with model '{model}': {e}")
                    break
            if isinstance(raw_verdicts, list):
                break

        if not isinstance(raw_verdicts, list):
            logger.warning("Secondary verification pass did not produce a valid verdict list; keeping candidate comments.")
            return candidate_comments

        keep_decisions: Dict[int, Tuple[bool, str]] = {}
        for item in raw_verdicts:
            if isinstance(item, dict) and "index" in item:
                idx = item.get("index")
                keep = bool(item.get("keep", True))
                reason = str(item.get("reason", ""))
                try:
                    idx = int(idx)
                    keep_decisions[idx] = (keep, reason)
                except (ValueError, TypeError):
                    pass

        verified = []
        for i, c in enumerate(candidate_comments):
            decision, reason = keep_decisions.get(i, (True, "No explicit verdict, retained by default"))
            if decision:
                verified.append(c)
            else:
                logger.info(
                    f"Secondary verification discarded comment on '{c.get('path')}:{c.get('line')}': {reason}"
                )

        logger.info(f"Secondary verification complete: {len(verified)}/{len(candidate_comments)} comment(s) approved.")
        return verified

    def _validate_comments(self, raw_comments: List[Dict[str, Any]], parsed_diff: ParsedDiff) -> List[Dict[str, Any]]:
        severity_rank = {
            "CRITICAL": 1,
            "WARNING": 2,
            "SUGGESTION": 3,
        }

        validated = []
        for item in raw_comments:
            path = item.get("path")
            line = item.get("line")
            body = item.get("body")
            target_code = item.get("target_code")
            raw_sev = str(item.get("severity", "WARNING")).strip().upper()
            severity = raw_sev if raw_sev in severity_rank else "WARNING"

            if not path or line is None or not body:
                continue

            # Discard self-retracted comments where the AI thought out loud and concluded no issue / no action needed
            if not self._is_actionable_comment(body, item):
                logger.info(f"Discarding non-actionable / self-retracted comment on '{path}:{line}': {body[:60]}...")
                continue

            # Ensure line number is a positive int
            try:
                line = int(line)
                if line <= 0:
                    continue
            except (ValueError, TypeError):
                continue

            # 1. Target code verification & line realignment
            extracted_target = target_code
            if not extracted_target:
                # Try to extract code snippet from backticks in comment body
                backtick_matches = re.findall(r"`([^`]{8,})`", body)
                if backtick_matches:
                    extracted_target = backtick_matches[0]

            if extracted_target:
                matched_line = parsed_diff.find_matching_line(path, extracted_target, preferred_line=line)
                if matched_line and matched_line != line:
                    logger.info(f"Realigned comment on '{path}' from line {line} to line {matched_line} (matched '{extracted_target[:40]}...')")
                    line = matched_line

            # 2. Strict line-in-diff validation & tight proximity snapping (<= 3 lines)
            is_valid_line = parsed_diff.is_line_in_diff(path, line)
            was_snapped = False
            if not is_valid_line:
                closest = parsed_diff.get_closest_valid_line(path, line, max_distance=3)
                if closest is not None:
                    line = closest
                    is_valid_line = True
                    was_snapped = True

            # 3. Suggestion safety verification & no-op suggestion discard
            if "```suggestion" in body:
                # Discard no-op / redundant suggestions where target line already matches suggested code
                if path in parsed_diff.line_contents and line in parsed_diff.line_contents[path]:
                    sugg_match = re.search(r"```suggestion\r?\n(.*?)\r?\n```", body, re.DOTALL)
                    if sugg_match:
                        sugg_code = sugg_match.group(1).strip()
                        sugg_lines = [l.strip() for l in sugg_code.splitlines() if l.strip()]
                        if sugg_lines:
                            target_lines = [
                                parsed_diff.line_contents[path].get(line + idx, "").strip()
                                for idx in range(len(sugg_lines))
                            ]
                            if target_lines == sugg_lines:
                                logger.info(
                                    f"Discarding redundant / no-op suggestion comment on '{path}:{line}' "
                                    f"(target code already matches suggested code): {body[:60]}..."
                                )
                                continue

                if not self._is_suggestion_safe(body, path, line, extracted_target, parsed_diff, was_snapped, is_valid_line):
                    lang = self._get_code_language(path)
                    body = re.sub(r"```suggestion\b", f"```{lang}", body)
                    logger.warning(
                        f"Comment on '{path}:{line}' has unsafe suggestion for target line; "
                        f"converted suggestion block to regular ```{lang} code block."
                    )

            # 4. Indentation alignment for validated GitHub 1-click suggestions
            if is_valid_line and "```suggestion" in body:
                body = self._align_suggestion_indentation(body, path, line, parsed_diff)

            validated.append({
                "path": path,
                "line": line,
                "body": body,
                "severity": severity,
                "is_valid_line": is_valid_line,
            })

        # Stable sort by severity: CRITICAL -> WARNING -> SUGGESTION
        validated.sort(key=lambda c: severity_rank.get(c.get("severity", "WARNING"), 99))
        return validated


class QuotaExceededException(Exception):
    pass


class HighDemandException(Exception):
    pass


"""One SQLite-backed Durable Object per authenticated user."""

import copy
import json
import re
import secrets
import threading
from urllib.parse import parse_qsl, urlsplit

from js import AbortSignal, crypto, fetch
from pyodide.ffi import run_sync, to_js
from workers import DurableObject

from ai_tutor.config import DEFAULT_CONFIG
from ai_tutor.eval import RiskRunner
from ai_tutor.features.base import FeatureContext
from ai_tutor.llm.base import LLMError
from ai_tutor.llm.registry import get_client
from ai_tutor.service import AgentService
from ai_tutor.storage import SCHEMA, Storage
from ai_tutor.web_api import get_api, post_api
from cloud_auth import HttpError, js_object, read_json, response

PROVIDERS = {
    "deepseek": ("DeepSeek", {"thinking": {"type": "disabled"}}),
    "openai": ("OpenAI", {"vision": True}),
    "anthropic": ("Anthropic", {"model": "claude-sonnet-4-6"}),
    "dashscope": ("通义千问", {}),
    "zhipu": ("智谱", {}),
    "moonshot": ("月之暗面", {}),
    "siliconflow": ("硅基流动", {}),
}
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,119}", re.ASCII)
API_KEY = re.compile(r"[!-~]{8,512}", re.ASCII)
IMAGE_DATA = re.compile(r"data:image/(?:png|jpeg|jpg|webp|gif);base64,", re.ASCII)
PROMPT_FIELDS = {"question", "subject", "student_answer", "answers", "level", "student_reply", "scenario"}
MODEL_ROUTES = {"/api/ask", "/api/ablate", "/api/risk"}
IMAGE_LIMIT = 1024 * 1024
IMAGE_COUNT = 2


def model_defaults(provider):
    return {**DEFAULT_CONFIG["llm"]["models"][provider], **PROVIDERS[provider][1]}


class DurableConnection:
    def __init__(self, sql):
        self.sql = sql

    def executescript(self, script):
        self.sql.exec(script)

    def execute(self, statement, parameters=()):
        return self.sql.exec(statement, *parameters)

    def commit(self):
        # Writes are committed by the Durable Object storage engine.
        pass

    def __enter__(self):
        # The enclosing Worker transaction covers multi-statement study mutations.
        return self

    def __exit__(self, *_):
        return False


class DurableStorage(Storage):
    def __init__(self, sql):
        self.db_path = "Cloudflare Durable Objects"
        self._lock = threading.RLock()
        self._conn = DurableConnection(sql)
        self._conn.executescript(SCHEMA)

    def _rows(self, sql, params=()):
        return [self._decode(row) for row in self._conn.execute(sql, params).toArray().to_py()]


class CloudService(AgentService):
    def risk_runner(self, output_dir=None):
        return RiskRunner(FeatureContext(storage=self.storage, client=self.client,
                                         config=self.config, router=self.router))


def worker_transport(url, payload, headers, timeout):
    try:
        upstream = run_sync(fetch(url, js_object({
            "method": "POST", "headers": {"Content-Type": "application/json", **headers},
            "body": json.dumps(payload, ensure_ascii=False), "redirect": "manual",
            "signal": AbortSignal.timeout(timeout * 1000),
        })))
        status = upstream.status
        if not upstream.ok:
            if upstream.body:
                run_sync(upstream.body.cancel())
            raise LLMError(f"模型提供方返回 HTTP {status}，请检查密钥、模型名称或账户额度")
        data = json.loads(run_sync(upstream.text()))
        if not isinstance(data, dict) or data.get("error"):
            raise LLMError("模型提供方返回了无效的响应")
        return data
    except LLMError:
        raise
    except Exception as exc:
        raise LLMError("连接模型提供方失败或超时") from exc


class AccountWorkspace(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        self.db = DurableStorage(ctx.storage.sql)
        self.db._conn.executescript(
            "CREATE TABLE IF NOT EXISTS model_keys (provider TEXT PRIMARY KEY, model TEXT NOT NULL, "
            "nonce TEXT NOT NULL, ciphertext TEXT NOT NULL)"
        )
        self.active_model_request = False

    async def fetch(self, request):
        parsed = urlsplit(request.url)
        path = parsed.path.rstrip("/")
        try:
            if request.method == "GET" and path == "/api/account/models":
                return response({"providers": self._models()})
            if request.method == "POST" and path == "/api/account/models":
                return response(await self._save_model(await read_json(request)))

            if request.method == "GET":
                query = dict(parse_qsl(parsed.query, max_num_fields=16))
                if "limit" in query:
                    query["limit"] = str(min(100, max(1, int(query["limit"]))))
                service = await self._service()
                body, status, content_type = get_api(service, path, query)
            elif request.method == "POST":
                limit = IMAGE_LIMIT * IMAGE_COUNT * 4 // 3 + 65_536 if path == "/api/ask" else 65_536
                payload = await read_json(request, limit)
                if path in MODEL_ROUTES:
                    body, status, content_type = await self._run_model(path, payload)
                else:
                    service = await self._service()
                    result = None

                    def mutate():
                        nonlocal result
                        result = post_api(service, path, payload)

                    self.ctx.storage.transactionSync(mutate)
                    body, status, content_type = result
            else:
                raise HttpError("请求方法不支持", 405)

            return response(body, status, content_type) if content_type else response(body, status)
        except HttpError as exc:
            return response({"error": str(exc)}, exc.status)
        except LookupError as exc:
            return response({"error": str(exc)}, 404)
        except (TypeError, ValueError, LLMError) as exc:
            return response({"error": str(exc)}, 400)
        except Exception as exc:
            print(f"Workspace request failed ({type(exc).__name__}, {path})")
            return response({"error": "工作区暂时不可用，请稍后重试"}, 500)

    def _models(self):
        configured = {r["provider"]: r["model"] for r in self.db._rows("SELECT provider, model FROM model_keys")}
        return [{"id": pid, "name": value[0], "model": configured.get(pid, model_defaults(pid)["model"]),
                 "configured": pid in configured} for pid, value in PROVIDERS.items()]

    async def _cipher(self):
        secret = getattr(self.env, "MODEL_ENCRYPTION_KEY", None)
        if not secret or not re.fullmatch(r"[a-fA-F0-9]{64}", secret):
            raise HttpError("密钥存储尚未配置，请联系站点管理员", 503)
        return await crypto.subtle.importKey(
            "raw", to_js(bytes.fromhex(secret)), "AES-GCM", False, to_js(["encrypt", "decrypt"]),
        )

    def _cipher_params(self, provider, nonce):
        return js_object({"name": "AES-GCM", "iv": to_js(nonce),
                          "additionalData": to_js(f"{self.ctx.id}:{provider}".encode())})

    async def _save_model(self, body):
        provider = body.get("provider")
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise ValueError("请选择一个受支持的模型提供方")
        if body.get("remove") is True:
            self.db._exec("DELETE FROM model_keys WHERE provider = ?", [provider])
            return {"providers": self._models()}
        model = body.get("model")
        key = body.get("api_key")
        if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
            raise ValueError("请输入有效的模型名称")
        if not isinstance(key, str) or not API_KEY.fullmatch(key):
            raise ValueError("请输入有效的 API Key")
        nonce = secrets.token_bytes(12)
        cipher = await self._cipher()
        encrypted = await crypto.subtle.encrypt(self._cipher_params(provider, nonce), cipher, to_js(key.encode()))
        self.db._exec(
            "INSERT INTO model_keys (provider, model, nonce, ciphertext) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(provider) DO UPDATE SET model=excluded.model, nonce=excluded.nonce, "
            "ciphertext=excluded.ciphertext",
            [provider, model, nonce.hex(), bytes(encrypted.to_py()).hex()],
        )
        return {"providers": self._models()}

    async def _service(self, load_keys=False, offline=False):
        config = copy.deepcopy(DEFAULT_CONFIG)
        config["app"]["data_dir"] = "/tmp"
        config["image"].update(max_bytes=IMAGE_LIMIT, max_images=IMAGE_COUNT)
        config["risk"]["comparison_models"] = ["mock"]
        models = {"mock": config["llm"]["models"]["mock"]}
        if not offline:
            credentials = self.db._rows("SELECT provider, model, nonce, ciphertext FROM model_keys")
            cipher = await self._cipher() if credentials and load_keys else None
            for row in credentials:
                provider = row["provider"]
                key = "configured"
                if cipher is not None:
                    plain = await crypto.subtle.decrypt(
                        self._cipher_params(provider, bytes.fromhex(row["nonce"])),
                        cipher, to_js(bytes.fromhex(row["ciphertext"])),
                    )
                    key = bytes(plain.to_py()).decode()
                models[provider] = {**model_defaults(provider), "model": row["model"],
                                    "api_key": key, "timeout": 90}
        default = next((name for name in PROVIDERS if name in models), "mock")
        config["llm"].update(default=default, models=models)
        client = get_client(config, transport=worker_transport if load_keys else None)
        return CloudService(config, storage=self.db, client=client)

    async def _run_model(self, path, payload):
        if self.active_model_request:
            raise HttpError("已有答疑或评测正在运行，请稍后再试", 409)
        self.active_model_request = True
        try:
            self._validate_prompt(payload)
            offline = path == "/api/risk"
            service = await self._service(load_keys=not offline, offline=offline)
            if offline:
                payload.update(model="mock", models=["mock"])
                payload["rounds"] = min(5, max(2, int(payload.get("rounds") or 3)))
            elif payload.get("model") and payload["model"] not in service.client.providers:
                raise ValueError("所选模型未配置 API Key")
            return post_api(service, path, payload)
        finally:
            self.active_model_request = False

    def _validate_prompt(self, payload):
        for field in PROMPT_FIELDS.intersection(payload):
            value = payload[field]
            if not isinstance(value, str) or len(value) > 10_000:
                raise ValueError("答疑文字字段最长 10,000 个字符")
        if payload.get("model") is not None and not isinstance(payload["model"], str):
            raise ValueError("请选择一个有效的模型")
        images = payload.get("images") or payload.get("image")
        if images:
            values = [images] if isinstance(images, str) else images
            if not isinstance(values, list) or len(values) > IMAGE_COUNT:
                raise ValueError(f"最多上传 {IMAGE_COUNT} 张图片")
            if any(not isinstance(image, str) or not IMAGE_DATA.match(image) for image in values):
                raise ValueError("请直接上传 PNG、JPEG、WebP 或 GIF 图片")

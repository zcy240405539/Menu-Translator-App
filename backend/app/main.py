import uuid
import re
import time
import os
from pathlib import Path
from io import BytesIO
from PIL import Image
from typing import List
from urllib.parse import urlparse
from fastapi import (
    BackgroundTasks,
    FastAPI,
    UploadFile,
    File,
    HTTPException,
    Depends, Body, Request, Response,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from app.core.database import get_db, engine, Base
from app.core.models import DishCache, DishImage, MenuCategory, User, UserCartState, UserMenuHistory, UserSubscription, UnitTranslation
from app.core.schemas import (
    SubscriptionResponse,
    AnalyzeTextRequest,
    DishDetailRequest,
    MenuUrlParseRequest,
    RecommendRequest,
    UserCartSyncRequest,
    UserMenuHistoryRequest,
    UserRegisterRequest,
    UserLoginRequest,
    GoogleLoginRequest,
    PasswordResetRequest,
    PasswordUpdateRequest,
    UserProfileUpdate,
    UserResponse,
)
from app.services.auth_service import (
    build_oauth_authorize_url,
    register_user as sb_register_user,
    login_user as sb_login_user,
    get_user_from_token as sb_get_user_from_token,
    google_login_or_register as sb_google_login_or_register,
    reset_password as sb_reset_password,
    delete_user_account as sb_delete_user_account,
    apple_login_with_id_token as sb_apple_login_with_id_token,
    check_user_has_password,
    update_user_password,
)
from fastapi import Header
from typing import Optional

from pydantic import BaseModel
class AppleIdTokenRequest(BaseModel):
    id_token: str
    nonce: Optional[str] = None

from app.services.image_service import supabase
from app.services.openrouter_service import (
    call_openrouter_for_dish_detail,
    call_openrouter_for_menu,
    call_openrouter_for_menu_layout,
    call_openrouter_for_missing_dish_details,
    call_openrouter_vision_for_menu,
    call_openrouter_translate_category_labels,
    extract_dish_candidates_from_ocr_blocks,
    call_openrouter_for_recommendation,
)
from app.services.dish_cache_service import (
    build_normalized_dish_key,
    infer_menu_cuisine,
    is_cacheable_normalized_name,
    resolve_dish_cuisine,
)
from app.services.image_service import get_or_create_dish_image
from app.services.category_service import get_or_create_menu_category, normalize_category_key
from app.services.menu_currency_service import apply_menu_currency_symbol
from app.core.i18n_service import get_language_options, normalize_lang, DEFAULT_SOURCE_LANGUAGE, DEFAULT_TARGET_LANGUAGE
from app.core.ui_i18n import (
    render_legal_page,
    request_language,
    reset_request_language,
    ui_text,
)
from app.services.document_text_service import (
    extract_markdown_from_file_bytes,
    extract_markdown_from_url,
    is_image_content,
    ocr_blocks_to_markdown,
    pdf_text_needs_layout_ocr,
    validate_public_http_url,
)
from app.services.google_translation_service import (
    translate_menu_result_with_google,
    translate_texts,
    google_translation_provider_name,
)
from app.language_modules import resolve_source_language
from app.language_modules import get_language_profile

# 创建数据库表
Base.metadata.create_all(bind=engine)


def ensure_database_schema_compatibility():
    from app.core.database import SessionLocal
    from sqlalchemy import text
    
    db = SessionLocal()
    try:
        try:
            db.execute(text("ALTER TABLE menu_categories DROP CONSTRAINT IF EXISTS menu_categories_normalized_key_key CASCADE"))
            db.execute(text("ALTER TABLE menu_categories DROP CONSTRAINT IF EXISTS menu_categories_normalized_key_target_language_uc CASCADE"))
            db.execute(text("ALTER TABLE menu_categories DROP CONSTRAINT IF EXISTS menu_categories_normalized_key_original_label_target_lang_uc CASCADE"))
            db.execute(text("ALTER TABLE menu_categories ADD CONSTRAINT menu_categories_normalized_key_original_label_target_lang_uc UNIQUE (normalized_key, original_label, target_language)"))
            db.commit()
        except Exception as ex:
            db.rollback()
            print(f"Warning: could not alter menu_categories constraint: {ex}")
            
        try:
            db.execute(text("ALTER TABLE dish_images ADD COLUMN IF NOT EXISTS rejected_urls JSONB DEFAULT '[]'::jsonb"))
            db.commit()
        except Exception as ex:
            db.rollback()
            print(f"Warning: could not add rejected_urls to dish_images: {ex}")

        try:
            db.execute(text("ALTER TABLE noise_keywords ADD COLUMN IF NOT EXISTS source_language TEXT"))
            db.execute(text("ALTER TABLE unit_translations ADD COLUMN IF NOT EXISTS source_language TEXT"))
            db.execute(text("ALTER TABLE noise_keywords DROP CONSTRAINT IF EXISTS noise_keywords_keyword_key CASCADE"))
            db.execute(text("ALTER TABLE noise_keywords DROP CONSTRAINT IF EXISTS noise_keywords_source_keyword_uc CASCADE"))
            db.execute(text("ALTER TABLE unit_translations DROP CONSTRAINT IF EXISTS unique_unit_lang CASCADE"))
            db.execute(text("ALTER TABLE unit_translations DROP CONSTRAINT IF EXISTS unique_unit_source_target_lang CASCADE"))
            db.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS noise_keywords_source_keyword_idx "
                "ON noise_keywords (coalesce(source_language, ''), lower(keyword))"
            ))
            db.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS unit_translations_source_target_idx "
                "ON unit_translations (coalesce(source_language, ''), lower(source_unit), target_lang)"
            ))
            db.commit()
        except Exception as ex:
            db.rollback()
            print(f"Warning: could not alter multilingual config tables: {ex}")

        migration_dir = Path(__file__).resolve().parents[1] / "migrations"
        for migration_name in (
            "20260723_restaurant_type_display_labels.sql",
            "20260726_expand_supported_languages.sql",
        ):
            try:
                migration_path = migration_dir / migration_name
                if migration_path.exists():
                    db.execute(text(migration_path.read_text(encoding="utf-8")))
                    db.commit()
            except Exception as ex:
                db.rollback()
                print(f"Warning: could not apply {migration_name}: {ex}")
    except Exception as e:
        print(f"Error ensuring database schema compatibility: {e}")
    finally:
        db.close()


ensure_database_schema_compatibility()

app = FastAPI(title="Menu Translator API")


@app.middleware("http")
async def apply_request_language(request: Request, call_next):
    query_language = request.query_params.get("lang") or request.query_params.get("target_lang")
    accept_language = request.headers.get("accept-language", "").split(",", 1)[0].split(";", 1)[0]
    token = request_language(query_language or accept_language)
    try:
        return await call_next(request)
    finally:
        reset_request_language(token)


# =========================
# Static
# =========================

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

app.mount(
    "/static",
    StaticFiles(directory=str(STATIC_DIR)),
    name="static",
)


@app.get("/app-ads.txt", response_class=PlainTextResponse)
def app_ads_txt():
    for path in [Path(__file__).parent / "app-ads.txt", Path(__file__).parent.parent / "app-ads.txt"]:
        if path.exists():
            try:
                return path.read_text(encoding="utf-8")
            except Exception as e:
                print(f"Error reading app-ads.txt: {e}")
    return "google.com, pub-8286400764174465, DIRECT, f08c47fec0942fa0"


def _support_email() -> str:
    return os.getenv("APP_SUPPORT_EMAIL", "support@aimenu.us.kg").strip() or "support@aimenu.us.kg"


@app.get("/account-deletion", response_class=HTMLResponse)
def account_deletion_page(lang: str = "en"):
    return HTMLResponse(render_legal_page("deletion", lang, _support_email()))


@app.get("/home/privacy-policy", response_class=HTMLResponse)
@app.get("/privacy-policy", response_class=HTMLResponse)
def privacy_policy_page(lang: str = "en"):
    return HTMLResponse(render_legal_page("privacy", lang, _support_email()))


@app.get("/terms-of-service", response_class=HTMLResponse)
def terms_of_service_page(lang: str = "en"):
    return HTMLResponse(render_legal_page("terms", lang, _support_email()))

# =========================
# Auth API Endpoints
# =========================

def to_user_response(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        role=user.role or "normal",
        phone=user.phone,
        avatar_url=user.avatar_url,
        diets=user.diets or [],
        allergies=user.allergies or [],
        budget=user.budget,
        taste=user.taste,
        preferred_language=user.preferred_language or "zh"
    )

def get_current_user(authorization: Optional[str] = Header(None), db: Session = Depends(get_db)) -> User:
    if not authorization:
        raise HTTPException(status_code=401, detail=ui_text("errors.missingAuthorization"))
    try:
        token = authorization.split(" ")[1]
    except Exception:
        raise HTTPException(status_code=401, detail=ui_text("errors.invalidAuthorization"))
    
    user = sb_get_user_from_token(db, token)
    if not user:
        raise HTTPException(status_code=401, detail=ui_text("errors.invalidSession"))
    return user


@app.post("/auth/register")
def register_user(request: UserRegisterRequest, db: Session = Depends(get_db)):
    try:
        res = sb_register_user(
            db=db,
            username=request.username,
            email=request.email,
            password=request.password,
            phone=request.phone,
            diets=request.diets,
            allergies=request.allergies,
            budget=request.budget,
            taste=request.taste,
            preferred_language=request.preferred_language,
        )
        return {"token": res["token"], "user": to_user_response(res["user"])}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/auth/login")
def login_user(request: UserLoginRequest, db: Session = Depends(get_db)):
    try:
        res = sb_login_user(db, request.email, request.password)
        return {"token": res["token"], "user": to_user_response(res["user"])}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/auth/google")
def google_login(request: GoogleLoginRequest, db: Session = Depends(get_db)):
    try:
        res = sb_google_login_or_register(
            db=db,
            email=request.email,
            name=request.name,
            avatar_url=request.avatar_url,
        )
        return {"token": res["token"], "user": to_user_response(res["user"])}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/auth/google/url")
def get_google_auth_url(redirect_to: str = "http://localhost:19006"):
    return get_oauth_auth_url("google", redirect_to)


@app.get("/auth/facebook/url")
def get_facebook_auth_url(redirect_to: str = "http://localhost:19006"):
    return get_oauth_auth_url("facebook", redirect_to)


@app.get("/auth/apple/url")
def get_apple_auth_url(redirect_to: str = "http://localhost:19006"):
    return get_oauth_auth_url("apple", redirect_to)


@app.get("/auth/oauth/{provider}/url")
def get_oauth_auth_url(provider: str, redirect_to: str = "http://localhost:19006"):
    try:
        return {"url": build_oauth_authorize_url(provider, redirect_to)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError:
        raise HTTPException(status_code=500, detail=ui_text("errors.serviceNotConfigured"))


@app.get("/auth/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)):
    return to_user_response(current_user)


@app.post("/auth/profile", response_model=UserResponse)
def update_profile(request: UserProfileUpdate, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if request.phone is not None:
        current_user.phone = request.phone
    if request.diets is not None:
        current_user.diets = request.diets
    if request.allergies is not None:
        current_user.allergies = request.allergies
    if request.budget is not None:
        current_user.budget = request.budget
    if request.taste is not None:
        current_user.taste = request.taste
    if request.preferred_language is not None:
        current_user.preferred_language = request.preferred_language
        
    db.commit()
    db.refresh(current_user)
    return to_user_response(current_user)


@app.get("/auth/has-password")
def has_password(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        has_pwd = check_user_has_password(db, current_user.id)
        return {"has_password": has_pwd}
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Unable to check password status") from exc


@app.put("/auth/password")
def update_password(request: PasswordUpdateRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        update_user_password(
            db=db,
            email=current_user.email,
            user_id=current_user.id,
            old_password=request.old_password,
            new_password=request.new_password,
        )
        return {"status": "success"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Unable to update password") from exc


@app.delete("/auth/account", status_code=204)
def delete_account(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        sb_delete_user_account(db, current_user)
        return Response(status_code=204)
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Unable to delete account") from exc


@app.post("/user/menu-history")
def save_user_menu_history(
    request: UserMenuHistoryRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        menu_result = request.menu_result or {}
        menu_hash = menu_result.get("image_hash") or menu_result.get("hash")
        target_language = request.target_lang or menu_result.get("target_language")

        history_record = None
        if menu_hash:
            history_record = (
                db.query(UserMenuHistory)
                .filter(
                    UserMenuHistory.user_id == current_user.id,
                    UserMenuHistory.menu_hash == menu_hash,
                    UserMenuHistory.target_language == target_language,
                )
                .first()
            )

        if not history_record:
            history_record = UserMenuHistory(user_id=current_user.id)
            db.add(history_record)

        history_record.menu_hash = menu_hash
        history_record.source_uri = request.source_uri
        history_record.target_language = target_language
        history_record.source_language = menu_result.get("source_language")
        history_record.business_name = menu_result.get("business_name")
        history_record.restaurant_type = menu_result.get("restaurant_type")
        history_record.currency = menu_result.get("currency")
        history_record.menu_result = menu_result

        db.commit()
        db.refresh(history_record)

        return {
            "id": history_record.id,
            "saved": True,
            "menu_hash": history_record.menu_hash,
        }

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/user/menu-history")
def get_user_menu_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    limit: int = 20,
):
    records = (
        db.query(UserMenuHistory)
        .filter(UserMenuHistory.user_id == current_user.id)
        .order_by(UserMenuHistory.updated_at.desc())
        .limit(max(1, min(limit, 50)))
        .all()
    )
    return {
        "items": [
            {
                "id": record.id,
                "menu_hash": record.menu_hash,
                "source_uri": record.source_uri,
                "target_language": record.target_language,
                "source_language": record.source_language,
                "business_name": record.business_name,
                "restaurant_type": record.restaurant_type,
                "currency": record.currency,
                "item_count": len((record.menu_result or {}).get("menu_items") or []),
                "updated_at": record.updated_at.isoformat() if record.updated_at else None,
                "created_at": record.created_at.isoformat() if record.created_at else None,
            }
            for record in records
        ]
    }


@app.get("/user/cart")
def get_user_cart(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    state = db.query(UserCartState).filter(UserCartState.user_id == current_user.id).first()
    return {
        "items": state.items if state else [],
        "updated_at": state.updated_at.isoformat() if state and state.updated_at else None,
    }


@app.put("/user/cart")
def update_user_cart(
    request: UserCartSyncRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        state = db.query(UserCartState).filter(UserCartState.user_id == current_user.id).first()

        if not state:
            state = UserCartState(user_id=current_user.id, items=request.items or [])
            db.add(state)
        else:
            state.items = request.items or []

        db.commit()
        db.refresh(state)

        return {
            "items": state.items or [],
            "updated_at": state.updated_at.isoformat() if state.updated_at else None,
        }

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/auth/logout")
def logout_user():
    return {"status": "success"}

@app.post("/auth/password-reset")
def password_reset(request: PasswordResetRequest):
    try:
        sb_reset_password(request.email)
        return {"status": "email sent"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/auth/avatar")
def upload_avatar(file: UploadFile = File(...), current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        if not file.content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail=ui_text("errors.imageRequired"))
            
        contents = file.file.read()
        ext = file.filename.split(".")[-1] if "." in file.filename else "jpg"
        filename = f"user-{current_user.id}-{uuid.uuid4().hex[:8]}.{ext}"
        storage_path = f"avatars/{filename}"
        
        try:
            supabase.storage.create_bucket("avatars", {"public": True})
        except Exception:
            pass
            
        supabase.storage.from_("avatars").upload(
            storage_path,
            contents,
            {
                "content-type": file.content_type,
                "upsert": "true",
            },
        )
        
        public_url = supabase.storage.from_("avatars").get_public_url(storage_path)
        
        current_user.avatar_url = public_url
        db.commit()
        db.refresh(current_user)
        
        return {"avatar_url": public_url}
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=ui_text("errors.avatarUploadFailed", error=str(e)),
        )

# =========================
# CORS
# =========================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    from fastapi.responses import JSONResponse
    import logging
    logger = logging.getLogger("uvicorn.error")
    logger.exception("Unhandled exception in API request: %s", str(exc))
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal Server Error: {str(exc)}"},
    )


def is_render_runtime() -> bool:
    return bool(
        os.getenv("RENDER")
        or os.getenv("RENDER_SERVICE_ID")
        or os.getenv("RENDER_EXTERNAL_URL")
    )


def get_requested_ocr_provider(ocr_provider: str | None = None) -> str:
    return (ocr_provider or os.getenv("OCR_PROVIDER", "") or "").strip().lower()


def should_use_google_vision_ocr(ocr_provider: str | None = None) -> bool:
    provider = get_requested_ocr_provider(ocr_provider)
    return provider in {"google_vision", "cloud_vision", "google-cloud-vision", "google"}


def should_use_vision_ocr(ocr_provider: str | None = None) -> bool:
    provider = get_requested_ocr_provider(ocr_provider)

    if provider in {"vision", "openrouter", "cloud"}:
        return True

    if provider in {"paddle", "local", "paddleocr"}:
        return False

    return is_render_runtime()


def get_effective_document_provider(
    document_provider: str | None = None,
    extracted_markdown: str = "",
) -> str:
    provider = (document_provider or os.getenv("DOCUMENT_TEXT_PROVIDER", "auto") or "auto").strip().lower()
    if provider in {"auto", ""} and str(extracted_markdown or "").lstrip().startswith("# Document AI"):
        return "document_ai"
    return provider or "auto"


def should_use_image_document_ai(
    document_provider: str | None = None,
    ocr_provider: str | None = None,
    source_lang: str | None = None,
) -> bool:
    provider = (document_provider or "").strip().lower()
    if provider in {"document_ai", "google_document_ai", "google_document", "cloud_document_ai"}:
        return True
    if provider in {"none", "off", "false", "disabled", "markitdown", "auto"}:
        return False

    requested_ocr_provider = (ocr_provider or "").strip().lower()
    if requested_ocr_provider and requested_ocr_provider not in {"auto"}:
        return False

    profile = get_language_profile(source_lang or "en")
    lang_env_key = f"IMAGE_DOCUMENT_PROVIDER_{profile.code.upper().replace('-', '_')}"
    default_provider = (
        os.getenv(lang_env_key)
        or os.getenv("IMAGE_DOCUMENT_PROVIDER")
        or profile.default_image_document_provider
        or "document_ai"
    ).strip().lower()
    return default_provider in {"document_ai", "google_document_ai", "google_document", "cloud_document_ai"}


def get_requested_structure_provider(structure_provider: str | None = None) -> str:
    return (structure_provider or os.getenv("MENU_STRUCTURE_PROVIDER", "auto") or "auto").strip().lower()


def _is_pdf_url(url: str | None = None) -> bool:
    if not url:
        return False
    return Path(urlparse(str(url)).path or "").suffix.lower() == ".pdf"


def get_effective_structure_provider(
    structure_provider: str | None = None,
    source_url: str | None = None,
    content_type: str | None = None,
    file_name: str | None = None,
) -> str:
    provider = get_requested_structure_provider(structure_provider)
    if provider in {"gemini", "google_gemini", "official_gemini", "google"}:
        return "gemini"
    if provider in {"openrouter", "router", "or"}:
        return "openrouter"
    if provider not in {"auto", ""}:
        return provider

    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    return "openrouter"


def is_gemini_structure_provider(structure_provider: str | None = None) -> bool:
    return get_effective_structure_provider(structure_provider) == "gemini"


def call_menu_structure_parser(
    extracted_markdown: str,
    target_lang: str,
    source_lang: str,
    structure_provider: str | None = None,
    source_url: str | None = None,
    content_type: str | None = None,
    file_name: str | None = None,
) -> dict:
    from app.services.rule_menu_parser import is_rule_menu_result_reliable

    requested_provider = get_requested_structure_provider(structure_provider)

    def short_error(exc: Exception | str) -> str:
        return re.sub(r"\s+", " ", str(exc)).strip()[:300]

    def build_rule_result(reason: Exception | str | None = None) -> dict:
        from app.services.rule_menu_parser import parse_menu_markdown_with_rules

        result = parse_menu_markdown_with_rules(
            extracted_markdown=extracted_markdown,
            target_lang=target_lang,
            source_lang=source_lang,
        )
        if result.get("menu_items"):
            result["_structure_provider_used"] = "rule_fallback"
            if reason:
                result["analysis_error"] = short_error(reason)
            return result
        raise RuntimeError(f"Menu structure parser failed and rule fallback found no items: {reason}")

    def prefer_more_complete_rule_result(model_result: dict, provider_name: str) -> dict:
        if requested_provider != "auto" or not isinstance(model_result, dict):
            return model_result
        model_count = len(model_result.get("menu_items") or [])
        try:
            rule_result = preflight_rule_result or build_rule_result()
        except Exception:
            return model_result
        if not is_rule_menu_result_reliable(rule_result):
            return model_result
        rule_count = len(rule_result.get("menu_items") or [])
        if rule_count >= max(20, int(model_count * 1.35)) and rule_count - model_count >= 10:
            rule_result["analysis_error"] = (
                f"{provider_name} returned {model_count} items; rule fallback found {rule_count} items."
            )
            return rule_result
        return model_result

    preflight_rule_result = None
    if requested_provider == "auto":
        try:
            preflight_rule_result = build_rule_result()
            min_rule_items = int(os.getenv("MENU_STRUCTURE_RULE_FAST_PATH_MIN_ITEMS", "20"))
            if (
                len(preflight_rule_result.get("menu_items") or []) >= min_rule_items
                and is_rule_menu_result_reliable(preflight_rule_result)
            ):
                return preflight_rule_result
        except Exception:
            preflight_rule_result = None

    effective_provider = get_effective_structure_provider(
        structure_provider=structure_provider,
        source_url=source_url,
        content_type=content_type,
        file_name=file_name,
    )
    if effective_provider == "gemini":
        from app.services.gemini_menu_service import call_gemini_for_menu

        try:
            result = call_gemini_for_menu(
                ocr_text=extracted_markdown,
                target_lang=target_lang,
                source_lang=source_lang,
            )
            if isinstance(result, dict):
                result["_structure_provider_used"] = "gemini"
            return prefer_more_complete_rule_result(result, "Gemini")
        except Exception as exc:
            if requested_provider != "auto":
                raise
            print(f"Gemini structure parser failed in auto mode; falling back to OpenRouter: {short_error(exc)}")
            try:
                rule_result = build_rule_result(exc)
                if len(rule_result.get("menu_items") or []) >= 20 and is_rule_menu_result_reliable(rule_result):
                    return rule_result
            except Exception:
                pass

    try:
        result = call_openrouter_for_menu(
            ocr_text=extracted_markdown,
            target_lang=target_lang,
            source_lang=source_lang,
        )
        if isinstance(result, dict):
            result["_structure_provider_used"] = "openrouter"
        return prefer_more_complete_rule_result(result, "OpenRouter")
    except Exception as exc:
        if requested_provider != "auto":
            raise
        print(f"OpenRouter structure parser failed in auto mode; using rule fallback: {short_error(exc)}")
        return build_rule_result(exc)


def call_menu_layout_structure_parser(
    ocr_blocks: list[dict],
    target_lang: str,
    source_lang: str,
    structure_provider: str | None = None,
) -> dict:
    effective_provider = get_effective_structure_provider(structure_provider)
    if effective_provider == "gemini":
        from app.services.gemini_menu_service import call_gemini_for_menu_layout

        try:
            result = call_gemini_for_menu_layout(
                ocr_blocks=ocr_blocks,
                target_lang=target_lang,
                source_lang=source_lang,
            )
            result["_structure_provider_used"] = "gemini"
            return result
        except Exception:
            if get_requested_structure_provider(structure_provider) != "auto":
                raise
            print("Gemini layout parsing failed; trying OpenRouter with the same coordinates.")

    result = call_openrouter_for_menu_layout(
        ocr_blocks=ocr_blocks,
        target_lang=target_lang,
        source_lang=source_lang,
    )
    result["_structure_provider_used"] = "openrouter"
    return result


def load_local_ocr_functions():
    from app.services.ocr_service import extract_layout_blocks_from_image, extract_text_from_image

    return extract_layout_blocks_from_image, extract_text_from_image


def is_price_segment(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    t_clean = re.sub(r"\s+", "", t)
    
    # Contains a number
    if not re.search(r"\d", t):
        return False
        
    # Just a number (possibly with decimal and currency prefix/suffix)
    if re.match(r"^[￥¥$€£]?\d+(?:\.\d+)?[元块刀]?$", t_clean):
        return True
        
    # Ends with common currency units or measure words
    price_units = r"(元|块|刀|usd|cny|eur|gbp|each|serving|pcs|份|位|人|只|隻|条|條|碗|盘|盤|杯|瓶|斤|两|兩|pot|basin|bowl|plate|cup|bottle|jin|liang|porción|tazón|pieza|taza|botella|plato|persona|gl|glass|oz|ml|l)"
    if re.search(price_units + r"\s*$", t.lower()):
        return True
        
    # Contains a slash followed by a unit (e.g. /份, /serving, /each)
    if re.search(r"/\s*\w+", t) or re.search(r"/\s*[\u4e00-\u9fa5]", t):
        return True
        
    # Starts with size keywords and contains number
    size_keywords = r"^(大份|小份|中份|大|小|中|large|medium|small|lg|md|sm|regular|reg|double|single|slice|each|per)"
    if re.search(size_keywords, t.lower()):
        return True
        
    # Contains common option structure like "12in: 13", "12": 13"
    if re.search(r"\w+in\s*:\s*\d+", t.lower()) or re.search(r"\d+in\s*:\s*\d+", t.lower()):
        return True

    return False


def split_joined_line(text: str) -> list[str]:
    segments = [s.strip() for s in text.split("|")]
    segments = [s for s in segments if s]
    if not segments:
        return []
        
    items = []
    current_item = []
    has_price = False
    
    for seg in segments:
        is_pr = is_price_segment(seg)
        if is_pr:
            current_item.append(seg)
            has_price = True
        else:
            if has_price:
                items.append(" | ".join(current_item))
                current_item = [seg]
                has_price = False
            else:
                current_item.append(seg)
                
    if current_item:
        items.append(" | ".join(current_item))
        
    return items


def vision_layout_to_ocr_blocks(vision_result: dict) -> list[dict]:
    lines = vision_result.get("layout_lines") or []
    if not lines:
        lines = [
            {"text": line, "line_role": "ocr_line", "y_order": index}
            for index, line in enumerate(vision_result.get("ocr_lines") or [])
        ]

    blocks = []

    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            continue

        text = str(line.get("text") or "").strip()
        description = str(line.get("description_text") or "").strip()
        price = line.get("price_text")
        role = str(line.get("line_role") or "").strip()

        if not text:
            continue

        parts = [text]
        if description:
            parts.append(description)
        if price:
            parts.append(str(price).strip())

        y_order = line.get("y_order")
        x_order = line.get("x_order")
        try:
            y = float(y_order)
        except (TypeError, ValueError):
            y = float(index)
        try:
            x = float(x_order)
        except (TypeError, ValueError):
            x = 0.0

        combined_text = " | ".join(part for part in parts if part)
        
        split_items = split_joined_line(combined_text)
        N = len(split_items)
        
        if N > 1:
            total_width = 100.0
            sub_width = total_width / N
            for k, split_text in enumerate(split_items):
                x_start = x * 100 + k * sub_width
                x_end = x_start + sub_width
                blocks.append({
                    "text": split_text,
                    "line_role": role,
                    "x_min": x_start,
                    "y_min": y * 40,
                    "x_max": x_end,
                    "y_max": y * 40 + 20,
                    "center_x": x_start + sub_width / 2.0,
                    "center_y": y * 40 + 10,
                    "confidence": 0.9,
                    "ocr_lang": "openrouter_vision",
                })
        else:
            blocks.append({
                "text": combined_text,
                "line_role": role,
                "x_min": x * 100,
                "y_min": y * 40,
                "x_max": x * 100 + 100,
                "y_max": y * 40 + 20,
                "center_x": x * 100 + 50,
                "center_y": y * 40 + 10,
                "confidence": 0.9,
                "ocr_lang": "openrouter_vision",
            })

    return blocks


def parse_image_with_vision(
    file_bytes: bytes,
    target_lang: str,
    source_lang: str,
    mime_type: str = "image/jpeg",
    ocr_provider: str | None = None,
    structure_provider: str | None = None,
) -> tuple[dict, list[dict]]:
    if should_use_google_vision_ocr(ocr_provider):
        from app.services.google_vision_service import extract_layout_blocks_from_image_with_google_vision

        ocr_blocks = extract_layout_blocks_from_image_with_google_vision(
            image_bytes=file_bytes,
            mime_type=mime_type,
            source_lang=source_lang,
        )
        vision_result = {}
        parser_prefix = "google_cloud_vision"
    else:
        vision_result = call_openrouter_vision_for_menu(
            image_bytes=file_bytes,
            mime_type=mime_type,
            target_lang=target_lang,
            source_lang=source_lang,
        )
        ocr_blocks = vision_layout_to_ocr_blocks(vision_result)
        parser_prefix = "openrouter_vision"

    if not ocr_blocks:
        return {
            "source_language": vision_result.get("source_language") or source_lang,
            "target_language": target_lang,
            "restaurant_type": vision_result.get("restaurant_type"),
            "menu_items": [],
            "menu_pricing": vision_result.get("menu_pricing") or [],
            "parser": f"{parser_prefix}_empty",
            "ocr_blocks": [],
        }, []

    try:
        result = call_menu_layout_structure_parser(
            ocr_blocks=ocr_blocks,
            target_lang=target_lang,
            source_lang=source_lang,
            structure_provider=structure_provider,
        )

        if not isinstance(result, dict):
            result = {}

    except Exception as layout_error:
        print(f"Vision layout parser failed, using rule fallback: {layout_error}")
        result = extract_dish_candidates_from_ocr_blocks(
            ocr_blocks=ocr_blocks,
            target_lang=target_lang,
            source_lang=source_lang,
        )
        result["parser"] = "openrouter_vision_rule_fallback"

    if vision_result.get("menu_pricing"):
        result["menu_pricing"] = vision_result.get("menu_pricing")

    if vision_result.get("business_name") and not result.get("business_name"):
        result["business_name"] = vision_result["business_name"]

    if vision_result.get("currency") and not result.get("currency"):
        result["currency"] = vision_result["currency"]

    result["parser"] = result.get("parser") or f"{parser_prefix}_layout_{get_requested_structure_provider(structure_provider)}"
    result["ocr_blocks"] = ocr_blocks

    return result, ocr_blocks


def extract_image_markdown_for_analysis(
    file_bytes: bytes,
    source_lang: str,
    target_lang: str,
    mime_type: str = "image/jpeg",
    ocr_provider: str | None = None,
    document_provider: str | None = None,
) -> tuple[str, list[dict], str]:
    if should_use_image_document_ai(
        document_provider=document_provider,
        ocr_provider=ocr_provider,
        source_lang=source_lang,
    ):
        from app.services.google_document_ai_service import (
            document_ai_result_to_markdown,
            process_document_with_document_ai,
        )

        try:
            result = process_document_with_document_ai(
                file_bytes=file_bytes,
                mime_type=mime_type or "image/jpeg",
            )
            ocr_blocks = result.get("blocks") or []
            return (
                document_ai_result_to_markdown(result),
                ocr_blocks,
                "image_google_document_ai_markdown_openrouter",
            )
        except Exception as exc:
            print("Image Document AI extraction failed. Falling back to configured OCR:", exc)

    if should_use_google_vision_ocr(ocr_provider):
        from app.services.google_vision_service import extract_layout_blocks_from_image_with_google_vision

        ocr_blocks = extract_layout_blocks_from_image_with_google_vision(
            image_bytes=file_bytes,
            mime_type=mime_type or "image/jpeg",
            source_lang=source_lang,
        )
        return (
            ocr_blocks_to_markdown(ocr_blocks, source_label="google_cloud_vision_ocr"),
            ocr_blocks,
            "image_google_cloud_vision_ocr_markdown_openrouter",
        )

    if should_use_vision_ocr(ocr_provider):
        vision_result = call_openrouter_vision_for_menu(
            image_bytes=file_bytes,
            mime_type=mime_type or "image/jpeg",
            target_lang=target_lang,
            source_lang=source_lang,
        )
        ocr_blocks = vision_layout_to_ocr_blocks(vision_result)
        return (
            ocr_blocks_to_markdown(ocr_blocks, source_label="openrouter_vision_ocr"),
            ocr_blocks,
            "image_vision_ocr_markdown_openrouter",
        )

    extract_layout_blocks_from_image, _ = load_local_ocr_functions()
    ocr_blocks = extract_layout_blocks_from_image(
        file_bytes,
        source_lang=source_lang,
    )

    if not ocr_blocks:
        print("OCR returned empty blocks. Falling back to OpenRouter Vision.")
        vision_result = call_openrouter_vision_for_menu(
            image_bytes=file_bytes,
            mime_type=mime_type or "image/jpeg",
            target_lang=target_lang,
            source_lang=source_lang,
        )
        ocr_blocks = vision_layout_to_ocr_blocks(vision_result)
        return (
            ocr_blocks_to_markdown(ocr_blocks, source_label="openrouter_vision_ocr_fallback"),
            ocr_blocks,
            "image_vision_ocr_markdown_fallback_openrouter",
        )

    return (
        ocr_blocks_to_markdown(ocr_blocks, source_label="paddleocr"),
        ocr_blocks,
        "image_paddleocr_markdown_openrouter",
    )

# =========================
# Health
# =========================

@app.get("/health")
@app.head("/health")
async def health():
    return {
        "status": "ok",
        "service": "AI Menu Backend"
    }


# =========================
# GET Cached Menu
# =========================

@app.get("/menus/cache/{image_hash}")
def get_cached_menu(image_hash: str, target_lang: str = "zh", db: Session = Depends(get_db)):
    from app.services.menu_cache_service import get_menu_cache
    record = get_menu_cache(db, image_hash, target_lang)
    if not record:
        raise HTTPException(status_code=404, detail=ui_text("errors.menuCacheNotFound"))
    
    result = record.structure_result or {}
    result["menu_items"] = record.menu_items or []
    result["ocr_blocks"] = record.ocr_blocks or []
    result["business_name"] = record.business_name
    result["currency"] = record.currency
    result["business_description"] = record.business_description or {}
    result["image_hash"] = record.image_hash
    apply_restaurant_type_display(
        db=db,
        result=result,
        target_lang=target_lang,
        source_lang=result.get("source_language") or record.source_language or "en",
    )
    return result
# =========================
# DB TEST
# =========================

@app.get("/db/test")
def db_test(db: Session = Depends(get_db)):
    try:
        dish_count = db.query(DishCache.id).count()
        image_count = db.query(DishImage.id).count()

        return {
            "status": "connected",
            "dish_cache_count": dish_count,
            "dish_images_count": image_count,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# =========================
# OCR
# =========================

@app.post("/menus/ocr")
async def menu_ocr(
    file: UploadFile = File(...),
    source_lang: str = "auto",
    ocr_provider: Optional[str] = None,
):
    try:
        file_bytes = await file.read()
        if should_use_google_vision_ocr(ocr_provider):
            from app.services.google_vision_service import call_google_vision_text_detection

            vision_result = call_google_vision_text_detection(
                image_bytes=file_bytes,
                mime_type=file.content_type or "image/jpeg",
                source_lang=source_lang,
            )
            blocks = vision_result.get("blocks") or []
            ocr_text = vision_result.get("text") or "\n".join(b["text"] for b in blocks if b.get("text"))
        elif should_use_vision_ocr(ocr_provider):
            vision_result = call_openrouter_vision_for_menu(
                image_bytes=file_bytes,
                mime_type=file.content_type or "image/jpeg",
                target_lang="zh",
                source_lang=source_lang,
            )
            blocks = vision_layout_to_ocr_blocks(vision_result)
            ocr_text = "\n".join(b["text"] for b in blocks if b.get("text"))
        else:
            _, extract_text_from_image = load_local_ocr_functions()
            ocr_text = extract_text_from_image(file_bytes, source_lang=source_lang)

        return {
            "ocr_text": ocr_text
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# =========================
# Layout OCR
# =========================

@app.post("/menus/layout")
async def menu_layout(
    file: UploadFile = File(...),
    source_lang: str = "auto",
    ocr_provider: Optional[str] = None,
):
    try:
        file_bytes = await file.read()
        if should_use_google_vision_ocr(ocr_provider):
            from app.services.google_vision_service import extract_layout_blocks_from_image_with_google_vision

            blocks = extract_layout_blocks_from_image_with_google_vision(
                image_bytes=file_bytes,
                mime_type=file.content_type or "image/jpeg",
                source_lang=source_lang,
            )
        elif should_use_vision_ocr(ocr_provider):
            vision_result = call_openrouter_vision_for_menu(
                image_bytes=file_bytes,
                mime_type=file.content_type or "image/jpeg",
                target_lang="zh",
                source_lang=source_lang,
            )
            blocks = vision_layout_to_ocr_blocks(vision_result)
        else:
            extract_layout_blocks_from_image, _ = load_local_ocr_functions()
            blocks = extract_layout_blocks_from_image(
                file_bytes,
                source_lang=source_lang,
            )

        return {
            "count": len(blocks),
            "blocks": blocks,
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# =========================
# Analyze
# =========================

@app.post("/menus/analyze")
def analyze_menu(
    request: AnalyzeTextRequest,
    structure_provider: Optional[str] = None,
):
    try:
        result = call_menu_structure_parser(
            extracted_markdown=request.ocr_text,
            target_lang=request.target_lang,
            source_lang=getattr(request, "source_lang", "en"),
            structure_provider=structure_provider,
        )
        result = translate_menu_result_with_google(
            result,
            target_lang=request.target_lang,
            source_lang=result.get("source_language") or getattr(request, "source_lang", "en") if isinstance(result, dict) else getattr(request, "source_lang", "en"),
        )
        apply_menu_currency_symbol(result, request.ocr_text)

        return result

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


class OrderTranslationRequest(BaseModel):
    texts: list[str]
    target_lang: str


@app.post("/menus/order-translation")
def translate_order(request: OrderTranslationRequest):
    if len(request.texts) > 100 or any(len(value) > 300 for value in request.texts):
        raise HTTPException(status_code=400, detail="Order text is too large")
    if google_translation_provider_name() == "google_cloud_translation_not_configured":
        raise HTTPException(status_code=503, detail="Order translation unavailable")
    try:
        translated = translate_texts(request.texts, target_lang=request.target_lang, source_lang="auto")
        return {"texts": [translated.get(value, value) for value in request.texts]}
    except Exception:
        raise HTTPException(status_code=503, detail="Order translation unavailable")

# =========================
# Parse Menu
# =========================

@app.post("/menus/parse")
async def parse_menu(
    file: UploadFile = File(...),
    target_lang: str = "zh",
    source_lang: str = "auto",
    ocr_provider: Optional[str] = None,
    document_provider: Optional[str] = None,
    structure_provider: Optional[str] = None,
):
    try:
        requested_source_lang = source_lang
        file_bytes = await file.read()
        mime_type = file.content_type or "application/octet-stream"
        file_name = file.filename or "menu"

        if is_image_content(mime_type, file_name):
            extracted_markdown, ocr_blocks, parser_name = extract_image_markdown_for_analysis(
                file_bytes=file_bytes,
                source_lang=source_lang,
                target_lang=target_lang,
                mime_type=mime_type,
                ocr_provider=ocr_provider,
                document_provider=document_provider,
            )
        else:
            extracted_markdown = extract_markdown_from_file_bytes(
                file_bytes=file_bytes,
                filename=file_name,
                content_type=mime_type,
                target_lang=target_lang,
                source_lang=source_lang,
                document_provider=document_provider,
            )
            ocr_blocks = []
            parser_name = "document_markitdown_openrouter"

        if not extracted_markdown:
            raise HTTPException(status_code=422, detail=ui_text("errors.noReadableText"))

        source_lang = resolve_source_language(
            requested_source_lang,
            extracted_markdown=extracted_markdown,
            ocr_blocks=ocr_blocks,
        )

        result = call_menu_structure_parser(
            extracted_markdown=extracted_markdown,
            target_lang=target_lang,
            source_lang=source_lang,
            structure_provider=structure_provider,
            content_type=mime_type,
            file_name=file_name,
        )
        if isinstance(result, dict) and (not result.get("source_language") or result.get("source_language") == "auto"):
            result["source_language"] = source_lang
        result = translate_menu_result_with_google(
            result,
            target_lang=target_lang,
            source_lang=result.get("source_language") or source_lang if isinstance(result, dict) else source_lang,
        )

        if not isinstance(result, dict):
            result = {}
        apply_menu_currency_symbol(result, extracted_markdown)

        result["ocr_blocks"] = ocr_blocks or [
            {
                "type": "markitdown",
                "text": extracted_markdown,
                "file_name": file_name,
            }
        ]
        result["parser"] = parser_name
        result["structure_provider"] = result.pop("_structure_provider_used", None) or get_effective_structure_provider(
            structure_provider=structure_provider,
            content_type=mime_type,
            file_name=file_name,
        )
        result["ocr_provider"] = ocr_provider or get_requested_ocr_provider() or "auto"
        result["document_provider"] = get_effective_document_provider(
            document_provider,
            extracted_markdown,
        )
        result["extracted_text_format"] = "markdown"
        result["extracted_text_preview"] = extracted_markdown[:12000]
        result["source_lang_request"] = requested_source_lang
        result["source_language_detected"] = source_lang
        apply_restaurant_type_display(
            db=db,
            result=result,
            target_lang=target_lang,
            source_lang=result.get("source_language") or source_lang,
        )

        return result

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/menus/parse/url")
async def parse_menu_url(
    request: MenuUrlParseRequest,
    document_provider: Optional[str] = None,
    structure_provider: Optional[str] = None,
    db: Session = Depends(get_db),
):
    try:
        safe_url = validate_public_http_url(request.url)
        extracted_markdown = extract_markdown_from_url(
            safe_url,
            target_lang=request.target_lang,
            source_lang=request.source_lang,
            document_provider=document_provider,
        )

        if not extracted_markdown:
            raise HTTPException(status_code=422, detail=ui_text("errors.noReadableText"))

        detected_source_lang = resolve_source_language(
            request.source_lang,
            extracted_markdown=extracted_markdown,
        )

        result = call_menu_structure_parser(
            extracted_markdown=extracted_markdown,
            target_lang=request.target_lang,
            source_lang=detected_source_lang,
            structure_provider=structure_provider,
            source_url=safe_url,
        )
        if isinstance(result, dict) and (not result.get("source_language") or result.get("source_language") == "auto"):
            result["source_language"] = detected_source_lang
        result = translate_menu_result_with_google(
            result,
            target_lang=request.target_lang,
            source_lang=result.get("source_language") or detected_source_lang if isinstance(result, dict) else detected_source_lang,
        )

        if not isinstance(result, dict):
            result = {}
        apply_menu_currency_symbol(result, extracted_markdown)

        result["ocr_blocks"] = [
            {
                "type": "markitdown",
                "text": extracted_markdown,
                "source_url": safe_url,
            }
        ]
        result["parser"] = "url_markitdown_openrouter"
        result["structure_provider"] = result.pop("_structure_provider_used", None) or get_effective_structure_provider(
            structure_provider=structure_provider,
            source_url=safe_url,
        )
        result["document_provider"] = get_effective_document_provider(
            document_provider,
            extracted_markdown,
        )
        result["source_url"] = safe_url
        result["extracted_text_format"] = "markdown"
        result["extracted_text_preview"] = extracted_markdown[:12000]
        result["source_lang_request"] = request.source_lang
        result["source_language_detected"] = detected_source_lang
        apply_restaurant_type_display(
            db=db,
            result=result,
            target_lang=request.target_lang,
            source_lang=result.get("source_language") or detected_source_lang,
        )

        return result

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# =========================
# AI Recommend
# =========================

@app.post("/menus/recommend")
def recommend_menu(request: RecommendRequest):
    try:
        result = call_openrouter_for_recommendation(
            menu_items=request.menu_items,
            people=request.people,
            diets=request.diets,
            allergies=request.allergies,
            budget=request.budget,
            taste=request.taste,
            target_lang=request.target_lang
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# =========================
# Dish Detail
# =========================

@app.post("/dish/detail")
def dish_detail(
    request: DishDetailRequest,
    db: Session = Depends(get_db),
):
    try:
        normalized_name = build_normalized_dish_key(
            request.dish_name,
            request.original_name,
            request.translated_name,
        )
        is_cacheable = is_cacheable_normalized_name(normalized_name)
        request_ingredients = request.ingredients or []
        request_context = {
            "original_name": request.original_name or request.dish_name,
            "translated_name": request.translated_name,
            "description": request.description,
            "ingredients": request_ingredients,
            "image_prompt": request.image_prompt,
            "cuisine": resolve_dish_cuisine(
                {
                    "original_name": request.original_name or request.dish_name,
                    "translated_name": request.translated_name,
                    "description": request.description,
                    "ingredients": request_ingredients,
                    "image_prompt": request.image_prompt,
                    "cuisine": request.cuisine,
                    "section_heading_original": request.section_heading_original,
                }
            ),
            "section_heading_original": request.section_heading_original,
        }

        cached = None
        cached_image = None
        rejected_urls = []

        if is_cacheable:
            cached = (
                db.query(DishCache)
                .filter(
                    DishCache.normalized_name == normalized_name,
                    DishCache.target_language == request.target_lang,
                )
                .first()
            )

            cached_image = (
                db.query(DishImage)
                .filter(DishImage.normalized_name == normalized_name)
                .first()
            )

            if cached_image:
                rejected_list = list(cached_image.rejected_urls or [])
                if request.refresh_image and request.reject_image_url:
                    if request.reject_image_url not in rejected_list:
                        rejected_list.append(request.reject_image_url)
                        cached_image.rejected_urls = rejected_list
                        db.commit()
                rejected_urls = rejected_list

        force_refresh = bool(request.refresh_image)

        if cached:
            dish_payload = {
                "original_name": cached.original_name or request.dish_name,
                "translated_name": request.translated_name or cached.translated_name,
                "description": request.description or cached.description,
                "ingredients": request_ingredients or cached.ingredients or [],
                "allergens": cached.allergens or [],
                "spicy_level": cached.spicy_level or 0,
                "image_prompt": request.image_prompt or cached.image_prompt,
                "cuisine": resolve_dish_cuisine(
                    {
                        "original_name": cached.original_name or request.dish_name,
                        "translated_name": request.translated_name or cached.translated_name,
                        "description": request.description or cached.description,
                        "ingredients": request_ingredients or cached.ingredients or [],
                        "image_prompt": request.image_prompt or cached.image_prompt,
                        "cuisine": request.cuisine or cached.cuisine,
                        "section_heading_original": request.section_heading_original,
                    }
                ),
                "section_heading_original": request.section_heading_original,
            }

            image_url = cached_image.image_url if (cached_image and not force_refresh) else None
            if image_url and image_url in rejected_urls:
                image_url = None
                force_refresh = True

            thumbnail_url = cached_image.thumbnail_url if (cached_image and not force_refresh) else None
            image_source = cached_image.source_type if (cached_image and not force_refresh) else None

            if not image_url:
                image_url = get_or_create_dish_image(
                    db=db,
                    dish=dish_payload,
                    normalized_name=normalized_name,
                    force_refresh=True,
                    rejected_urls=rejected_urls,
                )
                thumbnail_url = image_url
                image_source = "web_found_or_generated" if image_url else None

            return {
                "name": cached.translated_name,
                "description": cached.description,
                "ingredients": cached.ingredients or [],
                "allergens": cached.allergens or [],
                "spicy_level": cached.spicy_level or 0,
                "image_prompt": cached.image_prompt,
                "image_url": image_url,
                "thumbnail_url": thumbnail_url,
                "image_source": image_source,
                "cuisine": cached.cuisine,
                "source": "cache",
            }

        detail_name = (
            request.dish_name
            or request.original_name
            or request.translated_name
            or ""
        )

        result = call_openrouter_for_dish_detail(
            dish_name=detail_name,
            target_lang=request.target_lang,
            source_lang=request.source_lang,
        )

        normalized_name = build_normalized_dish_key(
            result.get("translated_name"),
            result.get("original_name"),
            request.translated_name,
            request.dish_name,
            request.original_name,
        )
        is_cacheable = is_cacheable_normalized_name(normalized_name)

        if is_cacheable:
            result["cuisine"] = resolve_dish_cuisine(
                {
                    "original_name": request.original_name or detail_name,
                    "translated_name": result.get("translated_name"),
                    "description": result.get("description"),
                    "ingredients": result.get("ingredients") or [],
                    "image_prompt": result.get("image_prompt"),
                    "cuisine": result.get("cuisine"),
                    "section_heading_original": request.section_heading_original,
                }
            )
            new_cache = DishCache(
                normalized_name=normalized_name,
                original_name=request.original_name or detail_name,
                translated_name=result.get("translated_name"),
                target_language=request.target_lang,
                description=result.get("description"),
                ingredients=result.get("ingredients") or [],
                allergens=result.get("allergens") or [],
                spicy_level=result.get("spicy_level") or 0,
                image_prompt=result.get("image_prompt"),
                cuisine=result.get("cuisine"),
                source_language=result.get("source_language") or request.source_lang,
            )

            db.add(new_cache)
            db.commit()

        dish_payload = {
            "original_name": request.original_name or request.dish_name,
            "translated_name": result.get("translated_name") or result.get("name"),
            "description": result.get("description"),
            "ingredients": result.get("ingredients") or [],
            "allergens": result.get("allergens") or [],
            "spicy_level": result.get("spicy_level") or 0,
            "image_prompt": result.get("image_prompt"),
            "cuisine": result.get("cuisine"),
            "section_heading_original": request.section_heading_original,
        }

        dish_payload = {
            **dish_payload,
            **{key: value for key, value in request_context.items() if value},
        }

        image_url = None
        if is_cacheable:
            curr_cached_image = db.query(DishImage).filter(DishImage.normalized_name == normalized_name).first()
            curr_url = curr_cached_image.image_url if curr_cached_image else None
            if force_refresh or (curr_url and curr_url in rejected_urls):
                image_url = get_or_create_dish_image(
                    db=db,
                    dish=dish_payload,
                    normalized_name=normalized_name,
                    force_refresh=True,
                    rejected_urls=rejected_urls,
                )
            else:
                image_url = get_or_create_dish_image(
                    db=db,
                    dish=dish_payload,
                    normalized_name=normalized_name,
                )

        return {
            **result,
            "image_url": image_url,
            "thumbnail_url": image_url,
            "image_source": "web_found_or_generated" if image_url else None,
            "source": "llm",
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# =========================
# Compress pictures
# =========================

def compress_image_bytes(file_bytes: bytes, max_size: int = None, quality: int = None) -> bytes:
    try:
        if max_size is None:
            max_size = int(os.getenv("MENU_IMAGE_MAX_SIZE", "2048"))
        if quality is None:
            quality = int(os.getenv("MENU_IMAGE_JPEG_QUALITY", "85"))

        img = Image.open(BytesIO(file_bytes))

        if img.mode != "RGB":
            img = img.convert("RGB")

        img.thumbnail((max_size, max_size))

        buffer = BytesIO()
        img.save(buffer, format="JPEG", quality=quality, optimize=True)

        return buffer.getvalue()

    except Exception as e:
        print("Image compression skipped:", e)
        return file_bytes
    

# =========================
# Translate category labels
# =========================

def is_useful_category_translation(value, original, target_lang):
    if not value:
        return False

    value = str(value).strip()
    original = str(original or "").strip()

    if not value:
        return False

    if value == original:
        return False

    if str(target_lang or "").lower().startswith("zh"):
        return any("\u4e00" <= ch <= "\u9fff" for ch in value)

    return True


def has_cjk_text(value) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(value or ""))


def has_latin_text(value) -> bool:
    return bool(re.search(r"[A-Za-z]", str(value or "")))


def needs_dish_language_enrichment(item, target_lang: str) -> bool:
    translated_name = item.get("translated_name")
    description = item.get("description")
    ingredients = item.get("ingredients") or []
    ingredient_text = " ".join(str(x) for x in ingredients) if isinstance(ingredients, list) else str(ingredients)

    if str(target_lang or "").lower().startswith("zh"):
        if not has_cjk_text(translated_name):
            return True
        if not description or (has_latin_text(description) and not has_cjk_text(description)):
            return True
        if ingredient_text and has_latin_text(ingredient_text) and not has_cjk_text(ingredient_text):
            return True
        return False

    return not translated_name or not description


def collect_category_translation_map(menu_items, target_lang):
    category_map = {}

    for item in menu_items:
        section_original = (
            item.get("section_heading_original")
            or item.get("category")
            or "Other"
        )

        section_translated = item.get("section_heading_translated")

        if is_useful_category_translation(
            section_translated,
            section_original,
            target_lang,
        ):
            category_map[section_original] = section_translated

    return category_map


def collect_existing_category_translation_map(db, labels, target_lang):
    category_map = {}
    normalized_labels = []

    for label in labels:
        normalized_labels.append((label, normalize_category_key(label)))

    if not normalized_labels:
        return category_map

    keys = list({key for _, key in normalized_labels})
    records = (
        db.query(MenuCategory)
        .filter(
            MenuCategory.target_language == target_lang,
            MenuCategory.normalized_key.in_(keys),
        )
        .all()
    )

    exact_records = {
        (record.normalized_key, record.original_label): record
        for record in records
    }
    fallback_records = {}
    for record in records:
        fallback_records.setdefault(record.normalized_key, record)

    for label, key in normalized_labels:
        record = exact_records.get((key, label)) or fallback_records.get(key)
        if not record:
            continue

        if is_useful_category_translation(record.translated_label, label, target_lang):
            category_map[label] = record.translated_label

    return category_map


def resolve_category_translation_map(db, labels, target_lang, source_lang, seed_map=None):
    category_map = dict(seed_map or {})
    category_map.update(collect_existing_category_translation_map(db, labels, target_lang))

    missing_labels = [
        label
        for label in labels
        if not is_useful_category_translation(category_map.get(label), label, target_lang)
    ]

    if missing_labels:
        try:
            translated_texts = translate_texts(
                texts=missing_labels,
                target_lang=target_lang,
                source_lang=source_lang,
            )
            translated_categories = {
                label: translated_texts.get(label)
                for label in missing_labels
                if translated_texts.get(label)
            }

            for label, translated in translated_categories.items():
                if is_useful_category_translation(translated, label, target_lang):
                    category_map[label] = translated

        except Exception as category_translate_error:
            print("Google category translation failed:", category_translate_error)

        still_missing_labels = [
            label
            for label in labels
            if not is_useful_category_translation(category_map.get(label), label, target_lang)
        ]

        if still_missing_labels:
            try:
                translated_categories = call_openrouter_translate_category_labels(
                    labels=still_missing_labels,
                    target_lang=target_lang,
                    source_lang=source_lang,
                )

                for label, translated in translated_categories.items():
                    if is_useful_category_translation(translated, label, target_lang):
                        category_map[label] = translated

            except Exception as category_translate_error:
                print("Fallback category translation failed:", category_translate_error)

    return category_map


def apply_category_records_to_items(db, items, target_lang, source_lang, seed_map=None):
    labels = []
    for item in items or []:
        section_original = (
            item.get("section_heading_original")
            or item.get("category")
            or "Other"
        )
        if section_original not in labels:
            labels.append(section_original)

    category_map = resolve_category_translation_map(
        db=db,
        labels=labels,
        target_lang=target_lang,
        source_lang=source_lang,
        seed_map=seed_map,
    )

    for item in items or []:
        section_original = (
            item.get("section_heading_original")
            or item.get("category")
            or "Other"
        )
        section_translated = (
            category_map.get(section_original)
            or item.get("section_heading_translated")
            or section_original
        )

        category_record = get_or_create_menu_category(
            db=db,
            original_label=section_original,
            source_language=source_lang,
            target_language=target_lang,
            translate_func=lambda original, target, text=section_translated: text,
        )

        item["category_id"] = category_record.id
        item["category_key"] = category_record.normalized_key
        item["category_display_name"] = category_record.translated_label
        item["section_heading_original"] = category_record.original_label
        item["section_heading_translated"] = category_record.translated_label

    return items or []


def target_language_candidates(target_lang: str) -> list[str]:
    candidates = []
    for value in (target_lang, normalize_lang(target_lang, "zh")):
        if value and value not in candidates:
            candidates.append(value)
    if "zh" in candidates and "zh-cn" not in candidates:
        candidates.append("zh-cn")
    return candidates


def get_menu_category_display_label(db, original_label: str, target_lang: str) -> str | None:
    if not original_label:
        return None

    label_candidates = [original_label]
    suffix_stripped = re.sub(r"\s+cuisine$", "", original_label, flags=re.IGNORECASE).strip()
    if suffix_stripped and suffix_stripped not in label_candidates:
        label_candidates.append(suffix_stripped)

    keys = [normalize_category_key(label) for label in label_candidates]
    languages = target_language_candidates(target_lang)
    records = (
        db.query(MenuCategory)
        .filter(
            MenuCategory.normalized_key.in_(keys),
            MenuCategory.target_language.in_(languages),
        )
        .all()
    )

    for label in label_candidates:
        for language in languages:
            for record in records:
                if record.target_language == language and record.original_label == label and record.translated_label:
                    return record.translated_label

    for language in languages:
        for record in records:
            if record.target_language == language and record.translated_label:
                return record.translated_label

    return None


def apply_restaurant_type_display(db, result: dict, target_lang: str, source_lang: str) -> dict:
    if not isinstance(result, dict):
        return result

    original_type = str(result.get("restaurant_type_original") or result.get("restaurant_type") or "").strip()
    if not original_type:
        return result

    display_label = get_menu_category_display_label(db, original_type, target_lang)
    if not display_label:
        return result

    result["restaurant_type_original"] = original_type
    result["restaurant_type"] = display_label
    return result


# =========================
# Async Tasks
# =========================

MENU_TASKS = {}
MENU_CACHE_SCHEMA_VERSION = 34
MENU_PARSE_INITIAL_DETAIL_LIMIT = int(os.getenv("MENU_PARSE_INITIAL_DETAIL_LIMIT", "0"))
MENU_PARSE_WRITE_DISH_CACHE_ON_PARSE = os.getenv(
    "MENU_PARSE_WRITE_DISH_CACHE_ON_PARSE",
    "false",
).lower() in {"1", "true", "yes"}

def run_menu_parse_task(
    task_id: str,
    file_bytes_list: list[bytes] | bytes,
    target_lang: str,
    source_lang: str = "en",
):
    try:
        from app.core.database import SessionLocal
        from app.services.dish_cache_service import (
            apply_cache_to_items,
            infer_menu_cuisine,
            resolve_dish_cuisine,
            upsert_dish_cache,
        )
        from app.services.menu_cache_service import (
            calculate_image_hash,
            get_menu_cache,
            upsert_menu_cache,
        )

        MENU_TASKS[task_id]["status"] = "processing"
        task_started_at = time.perf_counter()
        timings = {}

        task = MENU_TASKS[task_id]
        content_type = task.get("content_type", "") or "image/jpeg"
        source_lang = task.get("source_lang", source_lang) or "en"
        file_name = task.get("file_name") or "menu"
        source_url = task.get("source_url")
        ocr_provider = task.get("ocr_provider")
        document_provider = task.get("document_provider")
        structure_provider = task.get("structure_provider")
        effective_structure_provider = get_effective_structure_provider(
            structure_provider=structure_provider,
            source_url=source_url,
            content_type=content_type,
            file_name=file_name,
        )

        combined_bytes = file_bytes_list if isinstance(file_bytes_list, bytes) else b"".join(file_bytes_list)
        cache_material = combined_bytes + (
            f"|schema={MENU_CACHE_SCHEMA_VERSION}"
            f"|source={source_lang or ''}"
            f"|ocr={ocr_provider or ''}"
            f"|document={document_provider or ''}"
            f"|structure={effective_structure_provider}"
        ).encode("utf-8")
        image_hash = calculate_image_hash(cache_material)
        print("Calculated image_hash:", image_hash)
        db = SessionLocal()

        try:
            cached_menu = get_menu_cache(db, image_hash, target_lang)

            if cached_menu:
                result = cached_menu.structure_result or {}
                result["menu_items"] = cached_menu.menu_items or []
                result["ocr_blocks"] = cached_menu.ocr_blocks or []
                result["business_name"] = cached_menu.business_name
                result["currency"] = cached_menu.currency
                result["business_description"] = cached_menu.business_description or {}
                result["image_hash"] = image_hash

                if result.get("cache_schema_version") != MENU_CACHE_SCHEMA_VERSION:
                    print("Menu cache skipped because cache schema version changed.")
                elif any(needs_dish_language_enrichment(item, target_lang) for item in result["menu_items"]):
                    print("Menu cache skipped because translated fields need refresh.")
                else:
                    try:
                        result["menu_items"] = apply_category_records_to_items(
                            db=db,
                            items=result.get("menu_items") or [],
                            target_lang=target_lang,
                            source_lang=result.get("source_language") or source_lang,
                            seed_map=collect_category_translation_map(result.get("menu_items") or [], target_lang),
                        )
                    except Exception as category_error:
                        print("Cached menu category sync failed:", category_error)

                    apply_restaurant_type_display(
                        db=db,
                        result=result,
                        target_lang=target_lang,
                        source_lang=result.get("source_language") or source_lang,
                    )
                    result["cache_summary"] = {
                        "menu_cache_hit": True,
                        "total_items": len(result.get("menu_items", [])),
                    }
                    result["timings"] = {
                        "total_seconds": round(time.perf_counter() - task_started_at, 3),
                        "cache_hit": True,
                    }
                    MENU_TASKS[task_id] = {
                        "status": "done",
                        "result": result,
                        "error": None,
                    }
                    return

            # =========================
            # 没命中菜单缓存，才做 OCR + 第一轮 OpenRouter
            # =========================
            ocr_blocks = []
            extraction_started_at = time.perf_counter()

            if source_url:
                print("URL detected. Extracting Markdown with MarkItDown:", source_url)
                extracted_markdown = extract_markdown_from_url(
                    source_url,
                    target_lang=target_lang,
                    source_lang=source_lang,
                    document_provider=document_provider,
                )
                parser_name = "url_markitdown_openrouter"

            elif is_image_content(content_type, file_name):
                print(f"Images detected. Extracting OCR Markdown.")
                extracted_markdown = ""
                ocr_blocks = []
                parser_name = "default"
                
                # ensure it's a list
                f_list = file_bytes_list if isinstance(file_bytes_list, list) else [file_bytes_list]
                for idx, b in enumerate(f_list):
                    md, blocks, p_name = extract_image_markdown_for_analysis(
                        file_bytes=b,
                        source_lang=source_lang,
                        target_lang=target_lang,
                        mime_type=content_type or "image/jpeg",
                        ocr_provider=ocr_provider,
                        document_provider=document_provider,
                    )
                    if md:
                        extracted_markdown += f"\n\n<!-- Image {idx+1} -->\n{md}"
                    if blocks:
                        # Optionally adjust coordinates by shifting Y down so they don't overlap, 
                        # but OpenRouter usually doesn't care if there's multiple pages if we separate them.
                        for block in blocks:
                            # adding page attribute so the model knows
                            block["page"] = idx + 1
                        ocr_blocks.extend(blocks)
                    parser_name = p_name

            else:
                print("Document detected. Extracting Markdown with MarkItDown:", file_name, content_type)
                # For non-images, just use the first file for now (PDFs, etc.)
                first_file_bytes = file_bytes_list[0] if isinstance(file_bytes_list, list) else file_bytes_list
                extracted_markdown = extract_markdown_from_file_bytes(
                    file_bytes=first_file_bytes,
                    filename=file_name,
                    content_type=content_type,
                    target_lang=target_lang,
                    source_lang=source_lang,
                    document_provider=document_provider,
                )
                parser_name = "document_markitdown_openrouter"
                if (
                    ((content_type or "").split(";")[0] == "application/pdf" or Path(file_name).suffix.lower() == ".pdf")
                    and (document_provider or "auto").lower() == "auto"
                    and pdf_text_needs_layout_ocr(extracted_markdown)
                ):
                    from app.services.pdf_service import pdf_bytes_to_images

                    document_markdown = extracted_markdown
                    try:
                        extracted_markdown = ""
                        for index, image_bytes in enumerate(pdf_bytes_to_images(first_file_bytes), start=1):
                            page_markdown, page_blocks, _ = extract_image_markdown_for_analysis(
                                file_bytes=image_bytes,
                                source_lang=source_lang,
                                target_lang=target_lang,
                                mime_type="image/jpeg",
                                ocr_provider=ocr_provider,
                                document_provider=None,
                            )
                            if not page_blocks:
                                raise ValueError(f"No OCR blocks for PDF page {index}")
                            extracted_markdown += f"\n\n<!-- Image {index} -->\n{page_markdown}"
                            for block in page_blocks:
                                block["page"] = index
                            ocr_blocks.extend(page_blocks)
                        parser_name = "pdf_image_page_layout"
                    except Exception as exc:
                        print("PDF layout OCR skipped:", exc)
                        extracted_markdown = document_markdown
                        ocr_blocks = []

            timings["extraction_seconds"] = round(time.perf_counter() - extraction_started_at, 3)

            if not extracted_markdown:
                raise ValueError("No readable menu text was extracted.")

            detected_source_lang = resolve_source_language(
                source_lang,
                extracted_markdown=extracted_markdown,
                ocr_blocks=ocr_blocks,
            )
            requested_source_lang = source_lang
            source_lang = detected_source_lang

            analysis_started_at = time.perf_counter()
            if ocr_blocks and (is_image_content(content_type, file_name) or parser_name == "pdf_image_page_layout"):
                from app.services.menu_layout_service import parse_menu_layout_pages

                result = parse_menu_layout_pages(
                    ocr_blocks,
                    lambda blocks: call_menu_layout_structure_parser(
                        ocr_blocks=blocks,
                        target_lang=target_lang,
                        source_lang=detected_source_lang,
                        structure_provider=structure_provider,
                    ),
                )
                if parser_name != "pdf_image_page_layout":
                    parser_name = "image_page_layout"
            else:
                result = call_menu_structure_parser(
                    extracted_markdown=extracted_markdown,
                    target_lang=target_lang,
                    source_lang=detected_source_lang,
                    structure_provider=structure_provider,
                    source_url=source_url,
                    content_type=content_type,
                    file_name=file_name,
                )
            if isinstance(result, dict) and (not result.get("source_language") or result.get("source_language") == "auto"):
                result["source_language"] = detected_source_lang
            result = translate_menu_result_with_google(
                result,
                target_lang=target_lang,
                source_lang=result.get("source_language") or detected_source_lang if isinstance(result, dict) else detected_source_lang,
            )
            timings["analysis_seconds"] = round(time.perf_counter() - analysis_started_at, 3)

            if not isinstance(result, dict):
                result = {}
            apply_menu_currency_symbol(result, extracted_markdown)

            result["parser"] = parser_name
            result["structure_provider"] = result.pop("_structure_provider_used", None) or effective_structure_provider
            result["ocr_provider"] = ocr_provider or get_requested_ocr_provider() or "auto"
            result["document_provider"] = get_effective_document_provider(
                document_provider,
                extracted_markdown,
            )
            result["extracted_text_format"] = "markdown"
            result["extracted_text_preview"] = extracted_markdown[:12000]
            result["source_lang_request"] = requested_source_lang
            result["source_language_detected"] = detected_source_lang
            if source_url:
                result["source_url"] = source_url
            result["ocr_blocks"] = ocr_blocks or [
                {
                    "type": "markitdown",
                    "text": extracted_markdown,
                    "source_url": source_url,
                    "file_name": file_name,
                }
            ]

            if "menu_items" not in result:
                result["menu_items"] = []

            if "business_name" not in result:
                result["business_name"] = None

            if "currency" not in result:
                result["currency"] = None

            if "business_description" not in result or result["business_description"] is None:
                result["business_description"] = {}

            print("DEBUG OCR BLOCKS:", len(result.get("ocr_blocks", [])))
            print("DEBUG MENU ITEMS:", len(result.get("menu_items", [])))

            layout_lines = result.get("menu_items", []) or []
            source_language = result.get("source_language") or detected_source_lang
            menu_items = layout_lines

            for item in menu_items:
                if not item.get("source_language"):
                    item["source_language"] = source_language

            result["menu_items"] = menu_items
            result["ocr_blocks"] = result.get("ocr_blocks", ocr_blocks)

            menu_cuisine = infer_menu_cuisine(
                menu_items=menu_items,
                restaurant_type=result.get("restaurant_type") or "",
                business_name=result.get("business_name") or "",
            )
            if menu_cuisine != "Other":
                result["restaurant_type"] = menu_cuisine

            for item in menu_items:
                item["cuisine"] = resolve_dish_cuisine(item, menu_cuisine)


            # =========================
            # Collect category translations before dish_cache merge
            # =========================

            category_translation_map = collect_category_translation_map(
                menu_items,
                target_lang,
            )

            enriched_items, missing_items = apply_cache_to_items(
                db=db,
                menu_items=menu_items,
                target_lang=target_lang,
            )

            for item in enriched_items:
                item["cuisine"] = resolve_dish_cuisine(item, menu_cuisine)

            stale_cached_items = [
                item
                for item in enriched_items
                if item.get("cache_hit") and needs_dish_language_enrichment(item, target_lang)
            ]

            for item in stale_cached_items:
                item["cache_hit"] = False
                missing_items.append(item)

            missing_items = [
                item
                for item in missing_items
                if needs_dish_language_enrichment(item, target_lang)
            ]

            skipped_initial_detail_count = 0
            if MENU_PARSE_INITIAL_DETAIL_LIMIT >= 0 and len(missing_items) > MENU_PARSE_INITIAL_DETAIL_LIMIT:
                skipped_initial_detail_count = len(missing_items) - MENU_PARSE_INITIAL_DETAIL_LIMIT
                missing_items = missing_items[:MENU_PARSE_INITIAL_DETAIL_LIMIT]

            print("DEBUG MISSING DETAIL ITEMS:", len(missing_items))
            if skipped_initial_detail_count:
                print("DEBUG SKIPPED INITIAL DETAIL ITEMS:", skipped_initial_detail_count)
            missing_details = []
            if missing_items:
                detail_started_at = time.perf_counter()
                batch_size = 5

                for i in range(0, len(missing_items), batch_size):
                    batch = missing_items[i:i + batch_size]

                    try:
                        batch_details = call_openrouter_for_missing_dish_details(
                            dishes=batch,
                            target_lang=target_lang,
                            source_lang=source_lang,
                        )

                        if isinstance(batch_details, list):
                            missing_details.extend(batch_details)
                            print("DEBUG DETAIL BATCH DONE:", len(missing_details))

                    except Exception as e:
                        print("Batch dish detail failed, retrying one by one:", e)

                        for single_item in batch:
                            try:
                                single_details = call_openrouter_for_missing_dish_details(
                                    dishes=[single_item],
                                    target_lang=target_lang,
                                    source_lang=source_lang,
                                )

                                if isinstance(single_details, list):
                                    missing_details.extend(single_details)

                            except Exception as single_error:
                                print("Single dish detail failed:", single_error)

                                # 最差情况下也返回原文，不让前端空白
                                missing_details.append({
                                    "id": single_item.get("id"),
                                    "original_name": single_item.get("original_name"),
                                    "source_language": single_item.get("source_language") or source_lang,
                                    "translated_name": single_item.get("original_name"),
                                    "description": "",
                                    "ingredients": [],
                                    "allergens": [],
                                    "spicy_level": 0,
                                    "image_prompt": "",
                                    "cuisine": "Other",
                                    "section_heading_translated": single_item.get("section_heading_original"),
                                })

                timings["detail_seconds"] = round(time.perf_counter() - detail_started_at, 3)
            else:
                timings["detail_seconds"] = 0

            # =========================
            # Merge OpenRouter details back
            # =========================

            detail_map = {
                x.get("id"): x
                for x in missing_details
                if x.get("id")
            }

            final_items = []
            dish_cache_changed = False

            if not enriched_items:
                enriched_items = menu_items
            for item in enriched_items:
                if item.get("cache_hit"):
                    item["cuisine"] = resolve_dish_cuisine(item, menu_cuisine)
                    final_items.append(item)
                    continue

                detail = detail_map.get(item.get("id"))

                 # Define picture search variables
                if detail:
                    item.update(detail)

                cuisine = resolve_dish_cuisine(item, menu_cuisine)
                item["cuisine"] = cuisine

                dish_name = (
                    item.get("original_name")
                    or item.get("translated_name")
                    or ""
                )

                item["image_prompt"] = (
                    f"{cuisine} dish, {build_normalized_dish_key(item.get('original_name'), item.get('translated_name')) or dish_name}, plated restaurant food"
                ).strip()

                if detail or MENU_PARSE_WRITE_DISH_CACHE_ON_PARSE:
                    try:
                        upsert_dish_cache(
                            db=db,
                            dish=item,
                            target_lang=target_lang,
                            commit=False,
                        )
                        dish_cache_changed = True
                    except Exception as cache_error:
                        db.rollback()
                        dish_cache_changed = False
                        print("Dish cache upsert failed:", cache_error)

                final_items.append(item)

            if dish_cache_changed:
                try:
                    db.commit()
                except Exception as cache_commit_error:
                    db.rollback()
                    print("Dish cache batch commit failed:", cache_commit_error)

            enriched_items = final_items
            original_category_by_id = {
                item.get("id"): {
                    "section_heading_original": item.get("section_heading_original"),
                    "section_heading_translated": item.get("section_heading_translated"),
                    "category": item.get("category"),
                }
                for item in menu_items
                if item.get("id")
            }

            # =========================
            # Final Category Sync
            # Must run AFTER dish_cache merge
            # =========================

            all_category_originals = []

            for item in enriched_items:
                original_category = original_category_by_id.get(item.get("id"), {})
                section_original = (
                    original_category.get("section_heading_original")
                    or item.get("section_heading_original")
                    or original_category.get("category")
                    or item.get("category")
                    or "Other"
                )

                if section_original not in all_category_originals:
                    all_category_originals.append(section_original)

            category_translation_map = resolve_category_translation_map(
                db=db,
                labels=all_category_originals,
                target_lang=target_lang,
                source_lang=source_lang,
                seed_map=category_translation_map,
            )

            category_records_changed = False
            category_record_by_label = {}
            for section_original in all_category_originals:
                section_translated = (
                    category_translation_map.get(section_original)
                    or section_original
                )

                try:
                    category_record = get_or_create_menu_category(
                        db=db,
                        original_label=section_original,
                        source_language=source_lang,
                        target_language=target_lang,
                        translate_func=lambda original, target, text=section_translated: text,
                        commit=False,
                    )
                    category_records_changed = True
                    category_record_by_label[section_original] = category_record

                except Exception as category_error:
                    db.rollback()
                    category_records_changed = False
                    print("Final category upsert failed:", category_error)

            if category_records_changed:
                try:
                    db.flush()
                except Exception as category_flush_error:
                    db.rollback()
                    print("Final category batch flush failed:", category_flush_error)

            for item in enriched_items:
                original_category = original_category_by_id.get(item.get("id"), {})
                section_original = (
                    original_category.get("section_heading_original")
                    or item.get("section_heading_original")
                    or original_category.get("category")
                    or item.get("category")
                    or "Other"
                )
                category_record = category_record_by_label.get(section_original)
                if not category_record:
                    continue
                item["category_id"] = category_record.id
                item["category_key"] = category_record.normalized_key
                item["category_display_name"] = category_record.translated_label
                item["section_heading_original"] = category_record.original_label
                item["section_heading_translated"] = category_record.translated_label

            result["menu_items"] = enriched_items or menu_items
            result["ocr_blocks"] = result.get("ocr_blocks", ocr_blocks)
            result["image_hash"] = image_hash
            result["cache_summary"] = {
                "menu_cache_hit": False,
                "total_items": len(enriched_items),
                "dish_cache_hits": len([x for x in enriched_items if x.get("cache_hit")]),
                "dish_cache_misses": len([x for x in enriched_items if not x.get("cache_hit")]),
                "initial_detail_limit": MENU_PARSE_INITIAL_DETAIL_LIMIT,
                "initial_detail_skipped": skipped_initial_detail_count,
            }
            result["cache_schema_version"] = MENU_CACHE_SCHEMA_VERSION
            timings["total_seconds"] = round(time.perf_counter() - task_started_at, 3)
            result["timings"] = timings
            apply_restaurant_type_display(
                db=db,
                result=result,
                target_lang=target_lang,
                source_lang=result.get("source_language") or source_lang,
            )

            upsert_menu_cache(
                db=db,
                image_hash=image_hash,
                target_lang=target_lang,
                result=result,
                ocr_blocks=result.get("ocr_blocks", ocr_blocks),
            )

        finally:
            db.close()

        MENU_TASKS[task_id] = {
            "status": "done",
            "result": result,
            "error": None,
        }

    except Exception as e:
        MENU_TASKS[task_id] = {
            "status": "error",
            "result": None,
            "error": str(e),
        }
        

# =========================
# Start Parse
# =========================

@app.post("/menus/parse/start")
async def start_parse_menu(
    background_tasks: BackgroundTasks,
    file: Optional[UploadFile] = File(None),
    files: List[UploadFile] = File([]),
    target_lang: str = "zh",
    source_lang: str = "auto",
    ocr_provider: Optional[str] = None,
    document_provider: Optional[str] = None,
    structure_provider: Optional[str] = None,
):
    try:
        all_files = []
        if file:
            all_files.append(file)
        if files:
            all_files.extend(files)
            
        if not all_files:
            raise HTTPException(status_code=400, detail=ui_text("errors.menuFileRequired"))

        file_bytes_list = []
        content_type = all_files[0].content_type or ""
        file_name = all_files[0].filename or "menu"

        for f in all_files:
            b = await f.read()
            if is_image_content(f.content_type or "", f.filename or ""):
                b = compress_image_bytes(b)
                content_type = "image/jpeg"
            file_bytes_list.append(b)

        task_id = str(uuid.uuid4())

        MENU_TASKS[task_id] = {
            "status": "queued",
            "result": None,
            "error": None,
            "content_type": content_type,
            "file_name": file_name,
            "source_lang": source_lang,
            "ocr_provider": ocr_provider,
            "document_provider": document_provider,
            "structure_provider": structure_provider,
        }

        background_tasks.add_task(
            run_menu_parse_task,
            task_id,
            file_bytes_list,
            target_lang,
            source_lang,
        )

        return {
            "task_id": task_id,
            "status": "queued",
        }

    except HTTPException:
        raise

    except Exception as e:
        print("Start parse failed:", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/menus/parse/url/start")
async def start_parse_menu_url(
    request: MenuUrlParseRequest,
    background_tasks: BackgroundTasks,
    document_provider: Optional[str] = None,
    structure_provider: Optional[str] = None,
):
    try:
        safe_url = validate_public_http_url(request.url)
        task_id = str(uuid.uuid4())
        url_bytes = safe_url.encode("utf-8")

        MENU_TASKS[task_id] = {
            "status": "queued",
            "result": None,
            "error": None,
            "content_type": "text/html",
            "file_name": "menu-url.html",
            "source_lang": request.source_lang,
            "source_url": safe_url,
            "document_provider": document_provider,
            "structure_provider": structure_provider,
        }

        background_tasks.add_task(
            run_menu_parse_task,
            task_id,
            url_bytes,
            request.target_lang,
            request.source_lang,
        )

        return {
            "task_id": task_id,
            "status": "queued",
        }

    except ValueError as e:
        print("Start URL parse rejected:", e)
        raise HTTPException(status_code=400, detail=str(e))

    except Exception as e:
        print("Start URL parse failed:", e)
        raise HTTPException(status_code=500, detail=str(e))
    
# =========================
# Task Status
# =========================

@app.get("/menus/parse/status/{task_id}")
async def get_parse_status(task_id: str):
    task = MENU_TASKS.get(task_id)

    if not task:
        raise HTTPException(
            status_code=404,
            detail=ui_text("errors.taskNotFound"),
        )

    return task

# =========================
# Multi-language Support
# =========================

@app.get("/i18n/languages")
def languages():
    return {
        "default_source_language": DEFAULT_SOURCE_LANGUAGE,
        "default_target_language": DEFAULT_TARGET_LANGUAGE,
        "languages": get_language_options(),
    }


@app.get("/i18n/units")
def get_unit_translations(db: Session = Depends(get_db)):
    translations = db.query(UnitTranslation).all()
    return [
        {
            "source_unit": t.source_unit,
            "source_language": t.source_language,
            "target_lang": t.target_lang,
            "translated_unit": t.translated_unit
        }
        for t in translations
    ]


def merge_images_vertically(image_bytes_list: list[bytes]) -> bytes:
    images = [Image.open(BytesIO(b)).convert("RGB") for b in image_bytes_list]

    width = max(img.width for img in images)
    total_height = sum(img.height for img in images)

    merged = Image.new("RGB", (width, total_height), "white")

    y = 0
    for img in images:
        merged.paste(img, (0, y))
        y += img.height

    buffer = BytesIO()
    merged.save(buffer, format="JPEG", quality=70, optimize=True)
    return buffer.getvalue()


@app.post("/auth/apple/id_token")
def login_with_apple_id_token(req: AppleIdTokenRequest, db: Session = Depends(get_db)):
    try:
        from app.services.auth_service import apple_login_with_id_token
        res = apple_login_with_id_token(db, req.id_token, req.nonce)
        return {
            "token": res["token"], 
            "access_token": res["token"], 
            "user": to_user_response(res["user"])
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

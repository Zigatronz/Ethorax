from __future__ import annotations
import importlib.util
import inspect
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.logger import logger


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

# Extensions storage root directory
EXTENSIONS_DIR: Path = BASE_DIR / "extensions"

# Userdata isolated extension data directory
USERDATA_EXTENSIONS_DIR: Path = BASE_DIR / "userdata" / "extensions"

# Constants configuration file
CONSTANTS_PATH: Path = BASE_DIR / "core" / "constants.json"

# Settings configuration file
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Default fallback extension icon and banner assets
DEFAULT_EXT_ICON_PATH: Path = BASE_DIR / "core" / "source" / "settings" / "extensions" / "ext_def_icon.svg"
DEFAULT_EXT_BANNER_PATH: Path = BASE_DIR / "core" / "source" / "settings" / "extensions" / "ext_def_banner.svg"
EXT_ASSET_SUFFIXES: tuple[str, ...] = (".svg", ".png", ".jpg", ".jpeg", ".ico")


def resolve_extension_asset(ext_folder: Path, stem: str, default_path: Path) -> str:
    # Resolves extensions/<ext_id>/<stem>.[svg|png|jpg|jpeg|ico] with fallback to default asset
    for suffix in EXT_ASSET_SUFFIXES:
        candidate: Path = ext_folder / f"{stem}{suffix}"
        if candidate.is_file():
            return str(candidate)
    return str(default_path)


def get_allowed_categories() -> List[str]:
    # Returns merged list of permitted extension categories from constants.json and settings.json
    base_cats: List[str] = ["entertainment", "utility", "productivity", "system"]
    if CONSTANTS_PATH.is_file():
        try:
            with open(CONSTANTS_PATH, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
                base_cats = list(data.get("extension_categories", base_cats))
        except Exception as exc:
            logger.warning(f"Could not read categories from constants: {exc}")

    if SETTINGS_PATH.is_file():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                s_data: Dict[str, Any] = json.load(file_handle)
                custom_cats: List[str] = list(s_data.get("custom_categories", []))
                for cat in custom_cats:
                    clean_cat: str = str(cat).strip().lower()
                    if clean_cat and clean_cat not in base_cats:
                        base_cats.append(clean_cat)
        except Exception as exc:
            logger.debug(f"Could not read custom categories from settings: {exc}")

    return base_cats


def get_userdata_path(ext_name: Optional[str] = None) -> Path:
    # Resolves isolated persistent userdata folder for an extension
    target_name: Optional[str] = ext_name

    # Inspect call stack if extension name was not explicitly passed
    if target_name is None:
        stack: List[inspect.FrameInfo] = inspect.stack()
        for frame_info in stack[1:]:
            caller_file: str = frame_info.filename.replace("\\", "/")
            if "/extensions/" in caller_file:
                parts: List[str] = caller_file.split("/extensions/")[1].split("/")
                if len(parts) > 0 and parts[0]:
                    target_name = parts[0]
                    break

    # Fallback to general storage if caller was outside extensions
    if not target_name:
        target_name = "general"

    # Ensure isolated folder exists
    isolated_dir: Path = USERDATA_EXTENSIONS_DIR / target_name
    isolated_dir.mkdir(parents=True, exist_ok=True)
    return isolated_dir


class ExtensionManager:
    def __init__(self) -> None:
        self.extensions: Dict[str, Dict[str, Any]] = {}
        self._loaded_modules: Dict[str, Any] = {}
        self._active_extensions: set[str] = set()
        self.scan_extensions()

    def scan_extensions(self) -> Dict[str, Dict[str, Any]]:
        # Discovers all extensions located in the extensions/ directory
        self.extensions.clear()
        allowed_types: List[str] = get_allowed_categories()

        if not EXTENSIONS_DIR.is_dir():
            EXTENSIONS_DIR.mkdir(parents=True, exist_ok=True)
            return self.extensions

        for entry in EXTENSIONS_DIR.iterdir():
            if not entry.is_dir() or entry.name.startswith(".") or entry.name == "__pycache__":
                continue

            manifest_path: Path = entry / "extension.json"
            if not manifest_path.is_file():
                logger.debug(f"Skipping folder {entry.name}: missing extension.json")
                continue

            try:
                with open(manifest_path, "r", encoding="utf-8") as file_handle:
                    manifest: Dict[str, Any] = json.load(file_handle)

                ext_type: str = str(manifest.get("type", "")).lower()
                if ext_type not in allowed_types:
                    logger.warning(
                        f"Extension {entry.name} has invalid type '{ext_type}'. Allowed: {allowed_types}"
                    )
                    continue

                # Ensure author key is present (defaulting to Zigatronz)
                if "author" not in manifest or not str(manifest.get("author", "")).strip():
                    manifest["author"] = "Zigatronz"

                # Record metadata and path
                ext_id: str = str(manifest.get("id", entry.name))
                manifest["_id"] = ext_id
                manifest["_folder"] = str(entry)
                manifest["_main_file"] = str(entry / "main.py")
                manifest["_has_gui"] = (entry / "gui.py").is_file()
                manifest["_icon_path"] = resolve_extension_asset(entry, "icon", DEFAULT_EXT_ICON_PATH)
                manifest["_banner_path"] = resolve_extension_asset(entry, "banner", DEFAULT_EXT_BANNER_PATH)

                self.extensions[ext_id] = manifest
                logger.info(f"Loaded extension '{ext_id}' ({ext_type}) by {manifest['author']}")

            except Exception as exc:
                logger.error(f"Error reading extension manifest {manifest_path}: {exc}")

        return self.extensions

    def get_module(self, ext_id: str) -> Optional[Any]:
        # Public accessor returning the cached singleton module for an extension
        return self._get_or_load_module(ext_id)

    def _get_or_load_module(self, ext_id: str) -> Optional[Any]:
        # Dynamically loads and caches the main module for an extension as a single shared instance
        if ext_id in self._loaded_modules:
            return self._loaded_modules[ext_id]

        manifest: Optional[Dict[str, Any]] = self.extensions.get(ext_id)
        if not manifest:
            logger.error(f"Cannot load module: extension '{ext_id}' not found in manifest registry.")
            return None

        main_path: Path = Path(manifest["_main_file"])
        if not main_path.is_file():
            logger.error(f"Cannot load module: missing main.py for extension '{ext_id}' at {main_path}")
            return None

        canonical_name: str = f"extensions.{ext_id}.main"
        legacy_name: str = f"ext_{ext_id}"
        if canonical_name in sys.modules:
            existing_mod = sys.modules[canonical_name]
            self._loaded_modules[ext_id] = existing_mod
            sys.modules[legacy_name] = existing_mod
            return existing_mod

        try:
            spec = importlib.util.spec_from_file_location(canonical_name, str(main_path))
            if spec is None or spec.loader is None:
                logger.error(f"Failed to create import spec for extension '{ext_id}' at {main_path}")
                return None
            module = importlib.util.module_from_spec(spec)
            sys.modules[canonical_name] = module
            sys.modules[legacy_name] = module
            spec.loader.exec_module(module)
            self._loaded_modules[ext_id] = module
            logger.debug(f"Loaded and cached extension module '{canonical_name}'")
            return module
        except Exception as exc:
            sys.modules.pop(canonical_name, None)
            sys.modules.pop(legacy_name, None)
            logger.error(f"Failed to load module for extension '{ext_id}': {exc}", exc_info=True)
            return None

    def activate_extension(self, ext_id: str) -> None:
        # Executes the on_active lifecycle hook for an extension if defined
        if ext_id in self._active_extensions:
            return

        module = self._get_or_load_module(ext_id)
        if module and hasattr(module, "on_active"):
            try:
                logger.info(f"Calling on_active() lifecycle hook for extension '{ext_id}'")
                module.on_active()
            except Exception as exc:
                logger.error(f"Error executing on_active for '{ext_id}': {exc}")

        self._active_extensions.add(ext_id)

    def deactivate_extension(self, ext_id: str) -> None:
        # Executes the on_deactive lifecycle hook for an extension if defined
        if ext_id not in self._active_extensions:
            return

        module = self._get_or_load_module(ext_id)
        if module and hasattr(module, "on_deactive"):
            try:
                logger.info(f"Calling on_deactive() lifecycle hook for extension '{ext_id}'")
                module.on_deactive()
            except Exception as exc:
                logger.error(f"Error executing on_deactive for '{ext_id}': {exc}")

        self._active_extensions.discard(ext_id)

    def activate_all_enabled_extensions(self) -> None:
        # Invoked on application startup to activate all configured extensions
        enabled_exts: Dict[str, Dict[str, Any]] = self.get_enabled_extensions()
        logger.info(f"Activating all enabled extensions on startup: {list(enabled_exts.keys())}")
        for ext_id in enabled_exts.keys():
            self.activate_extension(ext_id)

    def deactivate_all_active_extensions(self) -> None:
        # Invoked on application exit to cleanly deactivate all running extensions
        active_ids: List[str] = list(self._active_extensions)
        logger.info(f"Deactivating all active extensions on exit: {active_ids}")
        for ext_id in active_ids:
            self.deactivate_extension(ext_id)

    def get_all_extensions(self) -> Dict[str, Dict[str, Any]]:
        # Returns all discovered extensions
        return self.extensions

    def get_enabled_extensions(self) -> Dict[str, Dict[str, Any]]:
        # Returns only the extensions that are currently enabled in settings
        from core.settings import load_settings
        settings: Dict[str, Any] = load_settings()
        enabled_ids: List[str] = list(settings.get("enabled_extensions", []))
        return {
            ext_id: manifest
            for ext_id, manifest in self.extensions.items()
            if ext_id in enabled_ids
        }

    def is_extension_enabled(self, ext_id: str) -> bool:
        # Checks if a given extension id is enabled
        from core.settings import load_settings
        settings: Dict[str, Any] = load_settings()
        enabled_ids: List[str] = list(settings.get("enabled_extensions", []))
        return ext_id in enabled_ids

    def enable_extension(self, ext_id: str) -> bool:
        # Enables an extension, persists configuration, and triggers on_active
        from core.settings import load_settings, save_settings
        settings: Dict[str, Any] = load_settings()
        enabled_ids: List[str] = list(settings.get("enabled_extensions", []))
        if ext_id not in enabled_ids:
            enabled_ids.append(ext_id)
            settings["enabled_extensions"] = enabled_ids
            save_settings(settings)
            logger.info(f"Extension '{ext_id}' enabled in settings.")

        try:
            from core.dependencies import check_and_notify_extension_dependencies
            check_and_notify_extension_dependencies(ext_id=ext_id, only_enabled=True)
        except Exception as dep_exc:
            logger.debug(f"Extension dependency check skipped for '{ext_id}': {dep_exc}")

        self.activate_extension(ext_id)
        self._invalidate_tool_registry_cache()
        return True

    def _invalidate_tool_registry_cache(self) -> None:
        try:
            from core.tool_registry import tool_registry

            tool_registry.invalidate_metadata_cache()
        except Exception:
            pass

    def disable_extension(self, ext_id: str) -> bool:
        # Disables an extension, triggers on_deactive, and persists configuration
        from core.settings import load_settings, save_settings
        self.deactivate_extension(ext_id)

        settings: Dict[str, Any] = load_settings()
        enabled_ids: List[str] = list(settings.get("enabled_extensions", []))
        if ext_id in enabled_ids:
            enabled_ids.remove(ext_id)
            settings["enabled_extensions"] = enabled_ids
            save_settings(settings)
            logger.info(f"Extension '{ext_id}' disabled in settings.")
        self._invalidate_tool_registry_cache()
        return True

    def update_extension_category(self, ext_id: str, new_category: str) -> bool:
        # Updates the category ('type') in an extension's extension.json manifest
        manifest: Optional[Dict[str, Any]] = self.extensions.get(ext_id)
        if not manifest:
            return False
        folder_path: Path = Path(manifest["_folder"])
        manifest_file: Path = folder_path / "extension.json"
        if not manifest_file.is_file():
            return False
        try:
            with open(manifest_file, "r", encoding="utf-8") as file_handle:
                raw_data: Dict[str, Any] = json.load(file_handle)
            raw_data["type"] = new_category.strip().lower()
            with open(manifest_file, "w", encoding="utf-8") as file_handle:
                json.dump(raw_data, file_handle, indent=4)
            manifest["type"] = new_category.strip().lower()
            logger.info(f"Updated extension '{ext_id}' category to '{new_category}'")
            return True
        except Exception as exc:
            logger.error(f"Failed to update category for '{ext_id}': {exc}")
            return False


    def reload_extensions(self) -> Dict[str, Any]:
        # Cleanly deactivates active extensions, purges cached modules, re-scans disk, and re-activates enabled ones
        logger.info("Reloading all Ethorax extensions...")
        self.deactivate_all_active_extensions()
        previous_ids: List[str] = list(set(list(self._loaded_modules.keys()) + list(self.extensions.keys())))
        self._loaded_modules.clear()
        for ext_id in previous_ids:
            ext_prefix: str = f"extensions.{ext_id}."
            for mod_key in list(sys.modules.keys()):
                if mod_key == f"ext_{ext_id}" or mod_key == f"extensions.{ext_id}" or mod_key.startswith(ext_prefix):
                    sys.modules.pop(mod_key, None)
        self.scan_extensions()
        try:
            from core.dependencies import check_and_notify_extension_dependencies
            check_and_notify_extension_dependencies(only_enabled=True)
        except Exception as dep_exc:
            logger.debug(f"Extension dependency check skipped during reload: {dep_exc}")
        self.activate_all_enabled_extensions()
        self._invalidate_tool_registry_cache()
        enabled_ids: List[str] = list(self.get_enabled_extensions().keys())
        logger.info(
            f"Extension reload completed: {len(self.extensions)} total discovered, {len(enabled_ids)} active."
        )
        return {
            "total": len(self.extensions),
            "active": len(enabled_ids),
            "enabled_extensions": enabled_ids,
        }


# Global singleton extension manager instance
extension_manager: ExtensionManager = ExtensionManager()

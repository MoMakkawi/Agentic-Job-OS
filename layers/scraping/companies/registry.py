"""Auto-discovery registry for concrete company scraper classes in `scrapers/companies/sites/`."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import threading
from typing import Type

from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import CompanyMeta

_SITES_PACKAGE = "layers.scraping.companies.sites"


class CompanyRegistry:
    """Thread-safe registry mapping company slug -> BaseCompanyScraper subclass."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._classes: dict[str, Type[BaseCompanyScraper]] = {}
        self._discovered = False

    def register(self, cls: Type[BaseCompanyScraper]) -> Type[BaseCompanyScraper]:
        """Register a concrete BaseCompanyScraper subclass using its `meta.slug`."""
        meta = getattr(cls, "meta", None)
        if not isinstance(meta, CompanyMeta) or not meta.slug.strip():
            raise ValueError(
                f"Company scraper class {cls.__name__} must define a valid meta: CompanyMeta with slug."
            )
        slug = meta.slug.strip().lower()
        existing = self._classes.get(slug)
        if existing is not None and existing is not cls:
            raise ValueError(
                f"Duplicate company slug '{slug}' registered by both "
                f"{existing.__module__}.{existing.__name__} and {cls.__module__}.{cls.__name__}."
            )
        self._classes[slug] = cls
        return cls

    def discover(self, *, force: bool = False) -> dict[str, Type[BaseCompanyScraper]]:
        """Idempotently import all modules in `layers.scraping.companies.sites` and collect scrapers."""
        with self._lock:
            if self._discovered and not force:
                return dict(self._classes)
            if force:
                self._classes.clear()

            pkg = importlib.import_module(_SITES_PACKAGE)
            pkg_path = getattr(pkg, "__path__", None)
            if pkg_path is not None:
                for mod_info in pkgutil.iter_modules(pkg_path):
                    if mod_info.name.startswith("_"):
                        continue
                    module = importlib.import_module(f"{_SITES_PACKAGE}.{mod_info.name}")
                    for _, obj in inspect.getmembers(module, inspect.isclass):
                        if (
                            obj is BaseCompanyScraper
                            or not issubclass(obj, BaseCompanyScraper)
                            or inspect.isabstract(obj)
                            or obj.__module__ != module.__name__
                        ):
                            continue
                        meta = getattr(obj, "meta", None)
                        if isinstance(meta, CompanyMeta) and meta.slug.strip():
                            self.register(obj)

            self._discovered = True
            return dict(self._classes)

    def get(self, slug: str) -> Type[BaseCompanyScraper]:
        """Return the registered company scraper class for `slug`."""
        classes = self.discover()
        key = (slug or "").strip().lower()
        cls = classes.get(key)
        if cls is None:
            available = ", ".join(sorted(classes)) or "(none)"
            raise ValueError(
                f"Unknown company scraper '{key}'. Registered companies: [{available}]."
            )
        return cls

    def list_classes(self) -> list[Type[BaseCompanyScraper]]:
        """Return all discovered company scraper classes sorted by slug."""
        classes = self.discover()
        return [classes[slug] for slug in sorted(classes)]


_DEFAULT_REGISTRY = CompanyRegistry()


def discover_companies(*, force: bool = False) -> dict[str, Type[BaseCompanyScraper]]:
    return _DEFAULT_REGISTRY.discover(force=force)


def register_company(cls: Type[BaseCompanyScraper]) -> Type[BaseCompanyScraper]:
    return _DEFAULT_REGISTRY.register(cls)


def get_company_class(slug: str) -> Type[BaseCompanyScraper]:
    return _DEFAULT_REGISTRY.get(slug)


def list_company_classes() -> list[Type[BaseCompanyScraper]]:
    return _DEFAULT_REGISTRY.list_classes()

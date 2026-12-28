"""Canonical Typst font manifest for SpatialOps Flight Deck.

Single source of truth for:
- White-label studio allowed font families (`STUDIO_ALLOWED_FONTS`)
- Preview & template safe font allowlist (`SAFE_FONT_NAMES`)
- Required upright/italic styles per family
- Pinned Google Fonts commit, relative URLs, output filenames, and SHA-256 checksums
- Alpine APK font packages installed in the production Docker image
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

FontRole = Literal["display", "body", "mono", "caption"]
StudioFontRole = Literal["display", "body", "mono"]
FontStyle = Literal["upright", "italic"]

GOOGLE_FONTS_COMMIT = "d50d12f162efc7bde4ce60f64b03949c56c9f317"
GOOGLE_FONTS_RAW_BASE_URL = (
    f"https://raw.githubusercontent.com/google/fonts/{GOOGLE_FONTS_COMMIT}"
)


@dataclass(frozen=True)
class FontFileSpec:
    """Pinned Google Fonts TTF asset bundled in Docker and/or CI."""

    env_var: str
    style: FontStyle
    weight: str
    google_fonts_path: str
    filename: str
    sha256: str
    bundled_in_docker_download: bool = True
    bundled_in_ci_download: bool = True

    @property
    def download_url(self) -> str:
        return f"{GOOGLE_FONTS_RAW_BASE_URL}/{self.google_fonts_path}"


@dataclass(frozen=True)
class FontFamilySpec:
    """Canonical specification of a supported Typst font family."""

    family: str
    roles: tuple[FontRole, ...]
    studio_roles: tuple[StudioFontRole, ...]
    required_styles: tuple[FontStyle, ...]
    files: tuple[FontFileSpec, ...] = ()
    alpine_package: str | None = None


FONT_MANIFEST: tuple[FontFamilySpec, ...] = (
    FontFamilySpec(
        family="Space Grotesk",
        roles=("display",),
        studio_roles=("display",),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_SPACEGROTESK_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf",
                filename="SpaceGrotesk.ttf",
                sha256="acad6de1fc93436f5c0f1f4137751ef04f1aea3063e7036535970ffcfbd79f72",
            ),
        ),
    ),
    FontFamilySpec(
        family="Inter",
        roles=("display", "body", "caption"),
        studio_roles=("display", "body"),
        required_styles=("upright",),
        alpine_package="font-inter",
        files=(
            FontFileSpec(
                env_var="FONT_INTER_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/inter/Inter%5Bopsz%2Cwght%5D.ttf",
                filename="Inter.ttf",
                sha256="29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031",
                bundled_in_docker_download=False,
                bundled_in_ci_download=True,
            ),
        ),
    ),
    FontFamilySpec(
        family="Barlow",
        roles=("display", "body"),
        studio_roles=("display", "body"),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_BARLOW_REGULAR_SHA256",
                style="upright",
                weight="regular",
                google_fonts_path="ofl/barlow/Barlow-Regular.ttf",
                filename="Barlow-Regular.ttf",
                sha256="95aa02c7c43096e0dd44d787ba6216864a67157e402adab59b35572e0c1577ea",
            ),
            FontFileSpec(
                env_var="FONT_BARLOW_BOLD_SHA256",
                style="upright",
                weight="bold",
                google_fonts_path="ofl/barlow/Barlow-Bold.ttf",
                filename="Barlow-Bold.ttf",
                sha256="84e6a4d61e7c3e21f3c50ea6a4f7e5303a3467864c038be6ea3759bab8d547f9",
            ),
        ),
    ),
    FontFamilySpec(
        family="Lora",
        roles=("display", "body", "caption"),
        studio_roles=("display", "body"),
        required_styles=("upright", "italic"),
        files=(
            FontFileSpec(
                env_var="FONT_LORA_REGULAR_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/lora/Lora%5Bwght%5D.ttf",
                filename="Lora.ttf",
                sha256="822a6621ccbe8d97d20ac88c1c41f5615c9c2c202eaa75f272cd452aac6475a7",
            ),
            FontFileSpec(
                env_var="FONT_LORA_ITALIC_SHA256",
                style="italic",
                weight="variable",
                google_fonts_path="ofl/lora/Lora-Italic%5Bwght%5D.ttf",
                filename="Lora-Italic.ttf",
                sha256="22d8d8854b53807aa664ca34f2031a9ed57a1d0dea296b8b96cdd3aad937a2b3",
            ),
        ),
    ),
    FontFamilySpec(
        family="JetBrains Mono",
        roles=("mono",),
        studio_roles=("mono",),
        required_styles=("upright",),
        alpine_package="font-jetbrains-mono",
        files=(
            FontFileSpec(
                env_var="FONT_JETBRAINSMONO_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf",
                filename="JetBrainsMono.ttf",
                sha256="48715a42ec242c21e9f02692891e147d022299a52e48d5e413e1a942193ffeda",
                bundled_in_docker_download=False,
                bundled_in_ci_download=True,
            ),
        ),
    ),
    FontFamilySpec(
        family="IBM Plex Mono",
        roles=("mono",),
        studio_roles=("mono",),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_IBMPLEXMONO_REGULAR_SHA256",
                style="upright",
                weight="regular",
                google_fonts_path="ofl/ibmplexmono/IBMPlexMono-Regular.ttf",
                filename="IBMPlexMono-Regular.ttf",
                sha256="6a3412f058c7d8dfd9170c41e85ade48e5156ecb89356110ca57a0a27734af46",
            ),
            FontFileSpec(
                env_var="FONT_IBMPLEXMONO_BOLD_SHA256",
                style="upright",
                weight="bold",
                google_fonts_path="ofl/ibmplexmono/IBMPlexMono-Bold.ttf",
                filename="IBMPlexMono-Bold.ttf",
                sha256="ac27abd6450a64dd94467580a02fe6235156d5b92f2926ebbc8e7489df64e0be",
            ),
        ),
    ),
    FontFamilySpec(
        family="Fira Code",
        roles=("mono",),
        studio_roles=("mono",),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_FIRACODE_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/firacode/FiraCode%5Bwght%5D.ttf",
                filename="FiraCode.ttf",
                sha256="9335b082b3c7850d98a64b584f3417f65355f3471278bb5eeb8c6c0e8657aeeb",
            ),
        ),
    ),
    FontFamilySpec(
        family="Roboto Mono",
        roles=("mono",),
        studio_roles=("mono",),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_ROBOTOMONO_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/robotomono/RobotoMono%5Bwght%5D.ttf",
                filename="RobotoMono.ttf",
                sha256="66a80e79d17e4c7cabd162e2916578a4cc08fd19eef6e2a643305eae9c567b2b",
            ),
        ),
    ),
    FontFamilySpec(
        family="Source Code Pro",
        roles=("mono",),
        studio_roles=("mono",),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_SOURCECODEPRO_SHA256",
                style="upright",
                weight="variable",
                google_fonts_path="ofl/sourcecodepro/SourceCodePro%5Bwght%5D.ttf",
                filename="SourceCodePro.ttf",
                sha256="b400fc584e10aff25d0e775ce181b4fc1c5ea1b5dc37b81aeb2084375b945790",
            ),
        ),
    ),
    FontFamilySpec(
        family="UnifrakturMaguntia",
        roles=("display",),
        studio_roles=(),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_UNIFRAKTURMAGUNTIA_SHA256",
                style="upright",
                weight="book",
                google_fonts_path="ofl/unifrakturmaguntia/UnifrakturMaguntia-Book.ttf",
                filename="UnifrakturMaguntia-Book.ttf",
                sha256="d64afc0547059dd2e4a78da48bda0aba0a9901be58c7f8c201a8b2b6b4492cc8",
            ),
        ),
    ),
    FontFamilySpec(
        family="UnifrakturCook",
        roles=("display",),
        studio_roles=(),
        required_styles=("upright",),
        files=(
            FontFileSpec(
                env_var="FONT_UNIFRAKTURCOOK_SHA256",
                style="upright",
                weight="bold",
                google_fonts_path="ofl/unifrakturcook/UnifrakturCook-Bold.ttf",
                filename="UnifrakturCook-Bold.ttf",
                sha256="ea002fa9c65f1a612af100e00d87ab65f16381f450020ec3d021f3dbf79a6dcd",
            ),
        ),
    ),
    FontFamilySpec(
        family="DejaVu Sans",
        roles=("display", "body", "caption"),
        studio_roles=(),
        required_styles=("upright",),
        alpine_package="font-dejavu",
        files=(),
    ),
)

_FONT_MANIFEST_BY_FAMILY: dict[str, FontFamilySpec] = {
    spec.family: spec for spec in FONT_MANIFEST
}

STUDIO_FONT_ROLES: tuple[StudioFontRole, ...] = ("display", "body", "mono")

STUDIO_ALLOWED_FONTS: dict[str, tuple[str, ...]] = {
    role: tuple(spec.family for spec in FONT_MANIFEST if role in spec.studio_roles)
    for role in STUDIO_FONT_ROLES
}

SAFE_FONT_NAMES: frozenset[str] = frozenset(spec.family for spec in FONT_MANIFEST)


def get_allowed_studio_fonts() -> dict[str, tuple[str, ...]]:
    """Return a copy of the studio font allowlist keyed by role (display/body/mono)."""
    return {role: tuple(families) for role, families in STUDIO_ALLOWED_FONTS.items()}


def get_safe_font_names() -> frozenset[str]:
    """Return the frozenset of all bundled/safe Typst font family names."""
    return SAFE_FONT_NAMES


def get_family_spec(family: str) -> FontFamilySpec | None:
    """Look up a font family specification by exact Typst family name."""
    return _FONT_MANIFEST_BY_FAMILY.get(family)


def iter_docker_font_files() -> tuple[FontFileSpec, ...]:
    """Return all Google Fonts TTF specs downloaded in Dockerfile."""
    return tuple(
        file_spec
        for family_spec in FONT_MANIFEST
        for file_spec in family_spec.files
        if file_spec.bundled_in_docker_download
    )


def iter_ci_font_files() -> tuple[FontFileSpec, ...]:
    """Return all Google Fonts TTF specs downloaded in .github/workflows/ci.yml."""
    return tuple(
        file_spec
        for family_spec in FONT_MANIFEST
        for file_spec in family_spec.files
        if file_spec.bundled_in_ci_download
    )


def get_docker_alpine_font_packages() -> tuple[str, ...]:
    """Return Alpine APK font packages installed in Dockerfile."""
    return tuple(
        family_spec.alpine_package
        for family_spec in FONT_MANIFEST
        if family_spec.alpine_package
    )

# configuration constants for app-publish
# centralized secrets and configuration values
from pathlib import Path
import sys

# Secrets cross only the public daz-secrets process protocol. Darren's
# machine-local provider keeps the encrypted storage implementation private and
# cannot invoke an operating-system credential UI.
import secrets_store

SERVICE_NAME = "app-publish"

# required secrets by the setting name modules import them as
REQUIRED_SECRETS = {
    "TEAM_ID": "team_id",
    "APPLE_ID": "apple_id",
    "BUNDLE_ID_PREFIX": "bundle_id_prefix",
    "API_KEY_ID": "api_key_id",
    "API_ISSUER_ID": "api_issuer_id",
    "API_PRIVATE_KEY": "api_private_key",
    "GITHUB_USER": "github_user",
    "CONTACT_FIRST_NAME": "contact_first_name",
    "CONTACT_LAST_NAME": "contact_last_name",
    "CONTACT_EMAIL": "contact_email",
    "CONTACT_PHONE": "contact_phone",
    "SUPPORT_DOMAIN": "support_domain",
    "SUPPORT_S3_BUCKET": "support_s3_bucket",
    "SUPPORT_CLOUDFRONT_ID": "support_cloudfront_id",
    "COMPANY_NAME": "company_name",
    "SUPPORT_EMAIL_DOMAIN": "support_email_domain",
}


# ##################################################################
# module attribute
# read a secret setting the first time something imports it, then keep it. Every read
# starts a provider process, so importing this file for its constants must read none.
def __getattr__(name: str) -> str | None:
    if name in REQUIRED_SECRETS:
        value = secrets_store.get_secret(SERVICE_NAME, REQUIRED_SECRETS[name]) or None
    elif name == "SUPPORT_EMAIL_PREFIX":
        value = secrets_store.get_secret(SERVICE_NAME, "support_email_prefix") or "support_"
    elif name == "CERTIFICATE_REPO":
        user = setting("GITHUB_USER")
        value = f"{user}/app_store_certificates" if user else None
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


# ##################################################################
# setting
# a secret setting by name, read at most once per process
def setting(name: str) -> str | None:
    return globals()[name] if name in globals() else __getattr__(name)


# paths
APP_PUBLISH_DIR = Path(__file__).parent.resolve()
SRC_ROOT = APP_PUBLISH_DIR.parent

# state file
STATE_FILE = ".app-publish.json"

# asset dimensions
ICON_SIZE = 1024  # master icon size
ICON_SIZES_IOS = [
    # (size, scale, idiom, filename_suffix)
    (20, 1, "ipad", "ipad-20x20@1x"),
    (20, 2, "iphone", "iphone-20x20@2x"),
    (20, 2, "ipad", "ipad-20x20@2x"),
    (20, 3, "iphone", "iphone-20x20@3x"),
    (29, 1, "ipad", "ipad-29x29@1x"),
    (29, 2, "iphone", "iphone-29x29@2x"),
    (29, 2, "ipad", "ipad-29x29@2x"),
    (29, 3, "iphone", "iphone-29x29@3x"),
    (40, 1, "ipad", "ipad-40x40@1x"),
    (40, 2, "iphone", "iphone-40x40@2x"),
    (40, 2, "ipad", "ipad-40x40@2x"),
    (40, 3, "iphone", "iphone-40x40@3x"),
    (60, 2, "iphone", "iphone-60x60@2x"),
    (60, 3, "iphone", "iphone-60x60@3x"),
    (76, 1, "ipad", "ipad-76x76@1x"),
    (76, 2, "ipad", "ipad-76x76@2x"),
    (83.5, 2, "ipad", "ipad-83.5x83.5@2x"),
    (1024, 1, "ios-marketing", "ios-marketing-1024x1024@1x"),
]

# screenshot device sizes (required by app store)
SCREENSHOT_DEVICES = [
    "iPhone 16 Pro Max",  # 6.7" - 1290x2796
    "iPhone 16 Plus",  # 6.5" - 1284x2778 (alternative 6.5")
    "iPad Pro 13-inch (M4)",  # 12.9" - 2048x2732
    "iPad Pro 11-inch (M4)",  # 11" - 1668x2388
]

# pipeline steps (in order)
PIPELINE_STEPS = [
    "detect",
    "structure",
    "git",
    "identity",
    "icon",
    "signing",
    "build",
    "screenshots",
    "metadata",
    "support",  # create/update support page
    "appstore_create",
    "privacy",
    "upload",
    "submit",
    "deploy",  # deploy to Starbuck (best-effort final step)
]

# steps that are best-effort: failure logs a warning but does not halt the pipeline
OPTIONAL_STEPS = {"deploy"}

# web tech indicators (files that suggest web-based project)
WEB_INDICATORS = [
    "index.html",
    "package.json",
    "vite.config.js",
    "vite.config.ts",
    "webpack.config.js",
    "next.config.js",
    "nuxt.config.js",
]

# swift/native indicators
SWIFT_INDICATORS = [
    "*.xcodeproj",
    "*.xcworkspace",
    "Package.swift",
    "*.swift",
]


# ##################################################################
# validate secrets
# check that all required secrets are present in daz-secrets
def validate_secrets() -> None:
    missing = [key for name, key in REQUIRED_SECRETS.items() if not setting(name)]
    if missing:
        print("Error: Missing required secrets in daz-secrets.")
        print(f"Service name: {SERVICE_NAME}")
        print("\nMissing secrets:")
        for key in missing:
            print(f"  - {key}")
        print("\nTo add a secret, run the prompt-free provider setup:")
        print("  python3 src/setup_secrets.py")
        print("\nOr pipe one directly without exposing it in argv:")
        print(f"  daz-secrets set {SERVICE_NAME} {missing[0]}")
        sys.exit(1)

"""Story video app. HEIC/HEIF photos (iPhone, some Samsung phones) open like any other photo when pillow-heif is
installed; iOS browsers usually convert to JPEG on upload, this covers the times they don't."""
try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # optional: without it HEIC uploads are refused with a clear message
    pass

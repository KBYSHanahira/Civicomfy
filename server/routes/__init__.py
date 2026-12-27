# ================================================
# File: server/routes/__init__.py
# ================================================
# This file imports all the individual route modules.
# When the `routes` package is imported by `server/__init__.py`,
# these imports will be executed, registering the routes with the
# ComfyUI server instance.

from . import CancelDownload
from . import ClearHistory
from . import DeleteModel
from . import DownloadModel
from . import GetBaseModels
from . import GetLocalModels
from . import RefreshModelInfo
from . import UpdateThumbnail
from . import GetModelDetails
from . import ModelFileSizes
from . import GetModelTypes
from . import GetModelDirs
from . import DirectorySettings
from . import GetStatus
from . import OpenPath
from . import RetryDownload
from . import SearchModels
from . import DownloadModelHF
from . import MaintenanceProgress
from . import GetOutputImages
from . import Thumbnails
from . import DeleteOutputImage
from . import SystemStats
from . import TagAutocomplete
from . import UploadToCivitai
from . import MyCivitaiPosts
from . import ModelRequirements
from . import Explore

print("[Civicomfy] All server route modules loaded.")

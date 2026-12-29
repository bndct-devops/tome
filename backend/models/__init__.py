# Import all SQLAlchemy models here so Alembic and the app can discover them.
from backend.models.user import User, UserPermission  # noqa: F401
from backend.models.book import Book, BookFile, BookTag  # noqa: F401
from backend.models.library import Library, SavedFilter, BookType  # noqa: F401
from backend.models.user_book_status import UserBookStatus  # noqa: F401
from backend.models.user_series_rating import UserSeriesRating  # noqa: F401
from backend.models.api_token import ApiToken  # noqa: F401
from backend.models.client_device import ClientDevice  # noqa: F401
from backend.models.series_meta import Arc, SeriesMeta  # noqa: F401
from backend.models.user_device import UserDevice  # noqa: F401
from backend.models.wish import Wish  # noqa: F401
from backend.models.notification import Notification  # noqa: F401
from backend.models.send_queue import SendQueueItem  # noqa: F401
from backend.models.user_dashboard import UserDashboard  # noqa: F401
from backend.models.ko_stats import PageStat, StatsImport, KoStatsBookMatch, KoHash  # noqa: F401
from backend.models.download_event import DownloadEvent  # noqa: F401
from backend.models.instance_setting import InstanceSetting  # noqa: F401
from backend.models.device_inventory import DeviceInventory, DeviceBook  # noqa: F401
from backend.models.yearbook import YearbookOffer, YearbookPrivateSeries  # noqa: F401
from backend.models.calibre_import import CalibreImport  # noqa: F401
from backend.models.chapter_stop import ChapterStop, ReadingBedtime  # noqa: F401
from backend.models.reader_turn import ReaderTurn  # noqa: F401

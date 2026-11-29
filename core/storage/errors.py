class TNKVStorageError(Exception):
    """Lỗi nền tảng cho tầng quản lý collection và snapshot."""


class InvalidCollectionNameError(TNKVStorageError):
    """Tên collection không hợp lệ hoặc không đúng định dạng cho phép."""


class CollectionNotFoundError(TNKVStorageError):
    """Collection hoặc workspace không tồn tại."""


class ReadOnlyCollectionError(TNKVStorageError):
    """Không được phép ghi/xóa trên collection chỉ đọc."""


class DocumentLimitExceededError(TNKVStorageError):
    """Vượt giới hạn số lượng tài liệu tối đa của workspace."""


class StorageUnavailableError(TNKVStorageError):
    """Không thể kết nối tới backend lưu trữ bền vững (Supabase)."""

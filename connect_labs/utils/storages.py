import threading

from storages.backends.s3boto3 import S3Boto3Storage
from storages.utils import clean_name

_SIGNER_LOCK = threading.Lock()


class StaticRootS3Boto3Storage(S3Boto3Storage):
    location = "static"
    default_acl = "public-read"


class MediaRootS3Boto3Storage(S3Boto3Storage):
    """Uploaded media: private, under media/, read through presigned URLs.

    The bucket is private (labs' exports bucket blocks all public access), so
    an unsigned object URL is a 403. `querystring_auth` makes `url()` sign a
    link that expires after `querystring_expire` seconds -- fetched when a
    person clicks, never stored.

    Links are signed with one client per process. django-storages keeps its
    connection per thread, and Django under ASGI gives each request a thread of
    its own, so every link built a new AWS session first: about 220 ms of CPU to
    do 1 ms of signing, for each photo on a page. A boto3 client may be shared
    between threads and renews its own credentials. A boto3 resource may not be
    shared, so reads and writes keep the per-thread connection.
    """

    location = "media"
    file_overwrite = False
    querystring_auth = True
    querystring_expire = 60 * 15
    _signer = None

    def _signing_client(self):
        if self._signer is None:
            with _SIGNER_LOCK:
                if self._signer is None:
                    self._signer = self.connection.meta.client
        return self._signer

    def url(self, name, parameters=None, expire=None, http_method=None):
        if self.custom_domain or not self.querystring_auth:
            return super().url(name, parameters=parameters, expire=expire, http_method=http_method)
        params = {
            **(parameters or {}),
            "Bucket": self.bucket_name,
            "Key": self._normalize_name(clean_name(name)),
        }
        return self._signing_client().generate_presigned_url(
            "get_object",
            Params=params,
            ExpiresIn=self.querystring_expire if expire is None else expire,
            HttpMethod=http_method,
        )

    def __getstate__(self):
        state = super().__getstate__()
        state.pop("_signer", None)  # a client cannot be pickled; the copy makes its own
        return state

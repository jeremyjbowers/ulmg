# ABOUTME: The static-file storage for the Spaces bucket the CDN serves: collectstatic uploads every file on every run.
# ABOUTME: App Platform builds stamp repo files with an old time, so Django's newer-copy check would skip changed files forever.

from storages.backends.s3 import S3Storage


class AlwaysUpload:
    """Report no modified time, so collectstatic replaces each copy instead of trusting dates."""

    def get_modified_time(self, name):
        raise NotImplementedError("Static copies are always replaced; their dates are not compared.")


class SpacesStaticStorage(AlwaysUpload, S3Storage):
    pass

# r2 storage bucket
from app.config import Config

class R2Storage:
    def __init__(self, bucket_name: str):
        self.bucket_name = bucket_name
        self.secret_key = Config.R2_SECRET_KEY
        self.access_key = Config.R2_ACCESS_KEY
        self.endpoint_url = Config.R2_ENDPOINT_URL
        self.account_id = Config.R2_ACCOUNT_ID
        # Initialize connection to R2 storage here

    def upload_file(self, file_path: str, destination_path: str):
        # Logic to upload file to R2 storage
        pass

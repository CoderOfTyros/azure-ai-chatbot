#generates a temporary connection URL for your frontend to connect securely to PubSub.
import azure.functions as func
from azure.messaging.webpubsubservice import WebPubSubServiceClient
import os, json

def main(req: func.HttpRequest) -> func.HttpResponse:
    service = WebPubSubServiceClient.from_connection_string(
        os.environ["WebPubSubConnectionString"], hub="realtime"
    )
    token = service.get_client_access_token()
    return func.HttpResponse(
        json.dumps({"url": token["url"]}),
        headers={"Content-Type": "application/json"}
    )

# ✅ When deployed:
# GET https://<your-function-app>.azurewebsites.net/api/realtime_negotiation
# returns { "url": "wss://<pubsub-endpoint>..." } which your frontend uses.
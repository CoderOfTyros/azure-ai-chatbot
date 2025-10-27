"""
Azure OpenAI Realtime API WebSocket Bridge with RAG Integration.

RAG is implemented as a function calling tool, allowing the AI to decide
when to retrieve context from the knowledge base.
"""

import os
import json
import base64
import asyncio
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
from openai import AsyncAzureOpenAI
from rag_integration import get_rag_retriever
from cosmos_session_manager import CosmosSessionManager

# Load environment variables from parent directory
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=env_path)

app = FastAPI(title="Azure OpenAI Realtime Bridge (RAG Tool)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


RAG_TOOL_DEFINITION = {
    "type": "function",
    "name": "search_knowledge_base",
    "description": "Search the knowledge base for relevant information to answer the user's question in English. Use this when you need context about stories, characters, or events. Only accept English queries.",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The English search query to find relevant passages in the knowledge base"
            }
        },
        "required": ["query"]
    }
}

@app.websocket("/realtime")
async def realtime_endpoint(client_ws: WebSocket):
    """
    WebSocket endpoint for real-time voice interaction with RAG.

    Handles bidirectional streaming between client and Azure OpenAI Realtime API.
    RAG is available as a function calling tool for the AI to use when needed.

    Query parameters:
        session_id (optional): Session ID for conversation persistence
    """
    await client_ws.accept()

    session_id = client_ws.query_params.get("session_id")
    if not session_id:
        import uuid
        session_id = str(uuid.uuid4())

    # Initialize session manager
    try:
        
        cosmos_uri = os.getenv("COSMOS_URI")
        cosmos_key = os.getenv("COSMOS_KEY")

        if not cosmos_uri or not cosmos_key:
          
            await client_ws.send_json({
                "type": "error",
                "message": "CosmosDB credentials not configured. Please check .env file."
            })
            await client_ws.close()
            return

        session_manager = CosmosSessionManager(session_id)

        await client_ws.send_json({
            "type": "session_info",
            "session_id": session_id,
            "message": "Session initialized"
        })
    except Exception as e:
        print(f"Error initializing session manager: {str(e)}")
        import traceback
        traceback.print_exc()
        await client_ws.send_json({
            "type": "error",
            "message": f"Failed to initialize session: {str(e)}"
        })
        await client_ws.close()
        return

    
    azure_endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    api_key = os.getenv("AZURE_OPENAI_API_KEY")
    deployment_name = os.getenv("AZURE_OPENAI_REALTIME_DEPLOYMENT", "gpt-realtime")

    if not azure_endpoint or not api_key:
        await client_ws.send_json({"type": "error", "message": "Missing Azure OpenAI credentials"})
        await client_ws.close()
        return

    # Track current assistant response for saving
    current_assistant_response = ""

    try:
        client = AsyncAzureOpenAI(
            azure_endpoint=azure_endpoint,
            api_key=api_key,
            api_version="2024-10-01-preview",
        )

        async with client.beta.realtime.connect(model=deployment_name) as connection:
            # Initialize RAG retriever
            rag = get_rag_retriever()

            # Configure system instructions with English-only guardrails
            system_instructions = (
                "You are an English-only voice assistant with access to a knowledge base of stories. "
                "CRITICAL GUARDRAIL: You must ONLY respond in English. If you detect non-English input, "
                "respond with: 'I'm sorry, I only support English. Please speak in English.' "
                "Do not attempt to understand or respond to non-English queries. "
                "\n"
                "IMPORTANT: You can ONLY answer questions using information from your knowledge base. "
                "For ANY question or topic (except simple greetings), you MUST use the search_knowledge_base function first. "
                "NEVER use your general knowledge to answer questions - ALWAYS search the knowledge base. "
                "If the search returns no relevant results, respond with: 'I don't have information about that in my knowledge base.' "
                "Do NOT make up answers or use information outside the knowledge base. "
                "\n"
                "For simple greetings only (hello, hi, how are you), respond briefly without searching. "
                "For ALL other questions, you must search the knowledge base first. "
                "Use short, clear sentences optimized for speech."
            )

           
            session_config = {
                "instructions": system_instructions,
                "voice": "alloy",
                "temperature": 0.8,
                "modalities": ["text", "audio"],
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {
                    "model": "whisper-1",
                    "language": "en"
                },
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": "medium",
                    "create_response": True,
                    "interrupt_response": True,
                },
                "tools": [RAG_TOOL_DEFINITION],
                "tool_choice": "auto",
            }

            await connection.session.update(session=session_config)
            await client_ws.send_json({"type": "session.ready"})

            pending_function_calls = {}

            async def from_client_to_azure():
                """Handle messages from client and forward to Azure OpenAI."""
                try:
                    while True:
                        message = await client_ws.receive_text()
                        data = json.loads(message)
                        message_type = data.get("type")

                        if message_type == "audio":
                            audio_base64 = data.get("audio")
                            if audio_base64:
                                await connection.input_audio_buffer.append(audio=audio_base64)

                        elif message_type == "commit":
                            await connection.input_audio_buffer.commit()

                        elif message_type == "stop":
                            break

                except (WebSocketDisconnect, Exception):
                    pass

            async def from_azure_to_client():
                """Handle events from Azure OpenAI and forward to client."""
                # nonlocal pending_function_calls
                nonlocal current_assistant_response
                try:
                    async for event in connection:
                        event_type = getattr(event, "type", "unknown")

                        # VAD detected user started speaking
                        if event_type == "input_audio_buffer.speech_started":
                            await client_ws.send_json({
                                "type": "speech_started",
                                "message": "User started speaking"
                            })
                            print("🎤 VAD: User started speaking")

                        # VAD detected user stopped speaking
                        elif event_type == "input_audio_buffer.speech_stopped":
                            await client_ws.send_json({
                                "type": "speech_stopped",
                                "message": "User stopped speaking"
                            })
                            print("🤫 VAD: User stopped speaking")

                        # Response was interrupted by user
                        elif event_type == "response.interrupted":
                            await client_ws.send_json({
                                "type": "response_interrupted",
                                "message": "AI response interrupted by user"
                            })
                            # Clear accumulated transcript since response was cut off
                            current_assistant_response = ""
                            print("🛑 VAD: Response interrupted!")

                        # User transcript completed
                        elif event_type == "conversation.item.input_audio_transcription.completed":
                            transcript = getattr(event, "transcript", "").strip()
                            await client_ws.send_json({
                                "type": "user_transcript",
                                "text": transcript
                            })

                            # Save user transcript to CosmosDB
                            if transcript:
                                try:
                                    session_manager.add_user_transcript(transcript)
                                except Exception as e:
                                    print(f"Error saving user transcript: {e}")
                                    import traceback
                                    traceback.print_exc()

                            # VAD with create_response=True handles response creation automatically
                            # No need to manually call connection.response.create()

                        # Function call arguments streaming
                        # elif event_type == "response.function_call_arguments.delta":
                        #     call_id = getattr(event, "call_id", None)
                        #     delta = getattr(event, "delta", "")

                        #     if call_id:
                        #         if call_id not in pending_function_calls:
                        #             pending_function_calls[call_id] = {
                        #                 "name": getattr(event, "name", ""),
                        #                 "arguments": ""
                        #             }
                        #         pending_function_calls[call_id]["arguments"] += delta

                        # Function call streaming completed - execute 
                        elif event_type == "response.function_call_arguments.done":
                            call_id = getattr(event, "call_id", None)
                            name = getattr(event, "name", "")
                            arguments = getattr(event, "arguments", "")

                            
                            if name == "search_knowledge_base":
                                try:
                                    args = json.loads(arguments) if arguments else {}
                                    query = args.get("query", "")

                                    passages = rag.search_knowledge_base(query, k=5)
                                    sources_formatted = rag.format_sources(passages)

                                    result = {
                                        "success": True,
                                        "sources": sources_formatted,
                                        "num_passages": len(passages)
                                    }
                                except Exception as e:
                                    result = {
                                        "success": False,
                                        "error": str(e)
                                    }
                            else:
                                result = {"error": f"Unknown function: {name}"}

                            # Send function result back to Azure
                            await connection.conversation.item.create(
                                item={
                                    "type": "function_call_output",
                                    "call_id": call_id,
                                    "output": json.dumps(result)
                                }
                            )

                           
                            await connection.response.create()

                        # Stream audio output - send immediately instead of buffering
                        elif event_type in ("response.audio.delta", "response.output_audio.delta"):
                            delta = getattr(event, "delta", "")
                            if delta:
                                
                                await client_ws.send_json({"type": "audio_delta", "audio": delta})

                        
                        elif event_type in ("response.audio.done", "response.output_audio.done"):
                            await client_ws.send_json({"type": "audio_done"})

                        # Stream audio transcript
                        elif event_type in ("response.audio_transcript.delta", "response.output_audio_transcript.delta"):
                            delta = getattr(event, "delta", "")
                            current_assistant_response += delta
                            await client_ws.send_json({"type": "transcript", "text": delta})

                        
                        elif event_type == "response.done":
                            # pending_function_calls.clear()

                            # Save assistant response to CosmosDB
                            if current_assistant_response.strip():
                                try:
                                    session_manager.add_assistant_response(current_assistant_response.strip())
                                    current_assistant_response = ""  # Reset for next response
                                except Exception as e:
                                    print(f"Error saving assistant response: {e}")
                                    import traceback
                                    traceback.print_exc()

                            await client_ws.send_json({"type": "response.done"})

                        
                        elif event_type == "error":
                            await client_ws.send_json({"type": "error", "message": str(event)})

                except (WebSocketDisconnect, Exception):
                    pass

           
            await asyncio.gather(
                from_client_to_azure(),
                from_azure_to_client(),
                return_exceptions=True,
            )

    except Exception as e:
        try:
            await client_ws.send_json({"type": "error", "message": str(e)})
        except Exception:
            pass
    finally:
        try:
            await client_ws.close()
        except Exception:
            pass




@app.get("/health")
async def health():
    return {"status": "ok", "service": "azure-openai-realtime-bridge-rag-tool"}

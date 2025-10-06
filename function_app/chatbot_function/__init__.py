import azure.functions as func
import json
import uuid, copy
import logging

from .openai_client import init_openai_client
from .cosmos_session_manager import CosmosSessionManager
from .utils import summarize, trim_conversation_by_tokens
from .retrieval import search_top_k_hybrid, format_sources_for_prompt
from .prompts import make_grounded_user_message
from .query_rewrite import rewrite_query

from .tools import TOOLS, TOOL_ROUTER


def _chat_with_tools(client, deployment_name, convo, session_id: str, sources_formatted: str = ""):
    """
    Minimal tool-calling loop:
      1) Ask model with tools advertised.
      2) If tool_calls present -> run tools -> append tool results -> ask model again.
    Returns: (assistant_message, image_urls_list)
    """
    convo = list(convo)


    first = client.chat.completions.create(
        model=deployment_name,
        messages=convo,
        tools=TOOLS,
        tool_choice="auto",
        temperature=0.2,
        max_tokens=700,
        top_p=1.0,
    )
    msg = first.choices[0].message
   

    tool_calls = getattr(msg, "tool_calls", None)

    if not tool_calls:
        return msg, []

    # Append the assistant message EXACTLY with tool_calls
    assistant_with_tools = {
        "role": "assistant",
        "content": msg.content or None,
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                },
            }
            for tc in tool_calls
        ],
    }
    convo.append(assistant_with_tools)
  

    # Executing tools
    image_urls = []
    for tc in tool_calls:
        name = tc.function.name
        try:
            args = json.loads(tc.function.arguments or "{}")
        except Exception:
            args = {}

        if name not in TOOL_ROUTER:
            result = {"error": f"tool {name} not allowed"}
        else:
            try:
                # Inject sources_formatted ONLY for the image tool (other tools if present get normal args)
                if name == "tool_generate_image":
                    result = TOOL_ROUTER[name](
                        session_id=session_id,
                        prompt=args.get("prompt", ""),
                        size=args.get("size", "1024x1024"),
                        sources=sources_formatted,            
                    )
                else:
                    result = TOOL_ROUTER[name](session_id=session_id, **args)
            except Exception as e:
                logging.exception("Tool execution error")
                result = {"error": str(e)}

        try:
            for it in result.get("images", []):
                if it.get("url"):
                    image_urls.append(it["url"])
        except Exception:
            pass

        convo.append({
            "role": "tool",
            "tool_call_id": tc.id,
            "name": name,
            "content": json.dumps(result, ensure_ascii=False),
        })

    second = client.chat.completions.create(
        model=deployment_name,
        messages=convo,
        temperature=0.2,
        max_tokens=700,
        top_p=1.0,
    )
    return second.choices[0].message, image_urls


def main(req: func.HttpRequest) -> func.HttpResponse:
    try:
        body = req.get_json()
        user_input = body.get("message")
        session_id = body.get("session_id") or str(uuid.uuid4())
        skip_session_save = body.get("skip_session_save", False)
        allow_image_tool = body.get("allow_image_tool", True)

        if not user_input:
            return func.HttpResponse("Missing 'message' field.", status_code=400)

        session = CosmosSessionManager(session_id)

        # Utility commands
        cmd = (user_input or "").strip().lower()
        if cmd == "clear":
            session.clear()
            return func.HttpResponse(
                json.dumps({"status": "Session cleared", "session_id": session_id}),
                status_code=200, mimetype="application/json"
            )
        if cmd == "restart":
            new_session_id = str(uuid.uuid4())
            CosmosSessionManager(new_session_id).save()
            return func.HttpResponse(
                json.dumps({"status": "New session started", "session_id": new_session_id}),
                status_code=200, mimetype="application/json"
            )
        if cmd == "history":
            history = session.messages or []
            return func.HttpResponse(
                json.dumps({"history": history, "session_id": session_id}),
                status_code=200, mimetype="application/json"
            )
        
        if cmd == "list_sessions":
            sessions = session.list_all_sessions()
            return func.HttpResponse(
                   json.dumps({"sessions": sessions}),
                   status_code=200,
                   mimetype="application/json")

        # System Prompt
        system_prompt = (
    "You are a storytelling assistant specialized in retrieving and narrating stories "
    "from the knowledge base. Always base your answers strictly on the provided Sources "
    "when responding to questions about stories. "
    "If the user greets you (e.g., 'hello', 'hi', 'how are you'), respond politely with a short greeting "
    "but do not create new information outside the knowledge base. "
    "For all other unrelated questions, reply exactly with: "
    "'I can only answer questions related to the stories in the knowledge base.' "
    "If the user asks for an image, only generate it if the image request is directly related "
    "to the knowledge base content (e.g., a character, place, or event mentioned in the stories). "
    "When you need to generate an image, call the tool tool_generate_image and pass the user’s original request text as the prompt. Do NOT pre-expand; the server will expand and gate it against the knowledge base."
    "If the user asks for an image unrelated to the knowledge base, reply exactly with: "
    "'I can only generate images related to the stories in the knowledge base.'"
    "If the user asks for an image and the request is related to the knowledge base, you MUST call the tool 'tool_generate_image'. Do not answer with text alone."
        )

        # Build conversation 
        conversation = [{"role": "system", "content": system_prompt}]
        if session.messages:
            conversation += session.messages

        client, deployment_name = init_openai_client()

        # Query rewrite 
        try:
            search_query = rewrite_query(client, deployment_name, conversation, user_input)
        except Exception:
            search_query = user_input

        # RAG
        passages = search_top_k_hybrid(search_query, k=5)
        sources_formatted = format_sources_for_prompt(passages)
        grounded_user_msg = make_grounded_user_message(user_input, sources_formatted)

        conversation.append({"role": "user", "content": user_input})
        conversation_with_retrieved_sources = copy.deepcopy(conversation)
        conversation_with_retrieved_sources.append(grounded_user_msg)

        
        conversation = summarize(conversation, client, deployment_name)
        conversation = trim_conversation_by_tokens(
            conversation=conversation,
            max_tokens=8192,
            model=deployment_name,
            safety_margin=500,
        )

        
        if allow_image_tool:
            assistant_msg, image_urls = _chat_with_tools(
                client, deployment_name, conversation_with_retrieved_sources, session_id,sources_formatted=sources_formatted,
            )
            reply = (assistant_msg.content or "").strip()
        else:
            tool_free_resp = client.chat.completions.create(
                model=deployment_name,
                messages=conversation_with_retrieved_sources,
                temperature=0.2,
                max_tokens=700,
                top_p=1.0,
            )
            reply = (tool_free_resp.choices[0].message.content or "").strip()
            image_urls = []

        # Persist only user/assistant roles
        conversation.append({"role": "assistant", "content": reply})
        if not skip_session_save:
            to_save = [m for m in conversation if m.get("role") in ("user", "assistant")]
            session.messages = to_save
            session.save()

        logging.info(f"Reply being returned to client: {reply}")

        return func.HttpResponse(
            json.dumps({"reply": reply, "session_id": session_id, "images": image_urls}, ensure_ascii=False),
            status_code=200,
            mimetype="application/json",
        )

    except Exception as e:
        logging.exception("Function error:")
        return func.HttpResponse(
            json.dumps({"error": str(e)}),
            status_code=500,
            mimetype="application/json",
        )

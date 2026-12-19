import json
from html.parser import HTMLParser
from urllib.parse import quote

class _EmailTextParser(HTMLParser):
    BLOCKS={"address","article","br","dd","div","dl","dt","fieldset","figcaption","figure","footer","form","h1","h2","h3","h4","h5","h6","header","hr","li","main","ol","p","pre","section","table","tr","ul"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag.lower() in self.BLOCKS: self.parts.append("\n")
    def handle_endtag(self,tag):
        if tag.lower() in self.BLOCKS: self.parts.append("\n")
    def handle_data(self,data):
        self.parts.append(data)

def html_to_text(value):
    if isinstance(value,list):
        value="\n".join(str(x) for x in value if x)
    if not value: return ""
    parser=_EmailTextParser()
    try:
        parser.feed(str(value)); parser.close()
        value="".join(parser.parts)
    except Exception:
        value=str(value)
    lines=[line.strip() for line in value.replace("\r","").split("\n")]
    result=[]
    for line in lines:
        if line or (result and result[-1]):
            result.append(line)
    return "\n".join(result).strip()



def members(data):
    if isinstance(data,list): return data
    if isinstance(data,dict):
        for key in ("hydra:member","member","items","data"):
            value=data.get(key)
            if isinstance(value,list): return value
    return []

def sender_address(value):
    if isinstance(value,dict): return value.get("address","?")
    if isinstance(value,list) and value and isinstance(value[0],dict): return value[0].get("address","?")
    return "?"

async def request(session, method, url, *, params=None, json_body=None, headers=None):
    # A descriptive User-Agent and explicit JSON headers improve compatibility
    # with providers that reject generic aiohttp clients.
    request_headers = {
        "Accept": "application/json",
        "User-Agent": "TEMPmail/1.0 (https://github.com/Xayrose/TEmpEmail)",
    }
    if headers:
        request_headers.update(headers)
    async with session.request(method, url, params=params, json=json_body, headers=request_headers) as r:
        raw = await r.text()
        if r.status == 204:
            data = {}
        else:
            try:
                data = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                data = {"response": raw[:500]}
        if r.status >= 400:
            detail = data.get("detail") or data.get("message") or data.get("title") or data
            raise RuntimeError(f"Почтовый сервис вернул HTTP {r.status}: {detail}")
        return data, dict(r.headers)

async def hydra_domains(session, base_url):
    result=[]
    for page in range(1,21):
        data,_=await request(session,"GET",base_url+"/domains",params={"page":page})
        items=members(data)
        for item in items:
            if not isinstance(item,dict): continue
            domain=str(item.get("domain") or "").strip().lower().lstrip("@")
            if domain and item.get("isActive",True) and not item.get("isPrivate",False):
                result.append(domain)
        try: total=int(data.get("hydra:totalItems")) if isinstance(data,dict) else None
        except (TypeError,ValueError): total=None
        if not items or (total is not None and len(result)>=total): break
    return list(dict.fromkeys(result))

async def create(provider, name, domain, session):
    name = (name or "").strip().lower()
    if provider in ("mailtm","mailgw"):
        base = "https://api.mail.gw" if provider=="mailgw" else "https://api.mail.tm"
        ds = await hydra_domains(session, base)
        dom = __import__("secrets").choice(ds) if domain in ("", "random") else domain
        if dom not in ds: raise ValueError(f"Домен {provider} недоступен")
        import secrets, string
        local = name or "".join(secrets.choice(string.ascii_lowercase+string.digits) for _ in range(13))
        address = local + "@" + dom
        password = secrets.token_urlsafe(28)
        account,_ = await request(session,"POST",base+"/accounts",json_body={"address":address,"password":password})
        auth,_ = await request(session,"POST",base+"/token",json_body={"address":address,"password":password})
        return address, {"token":auth["token"],"api_id":account["id"],"password":password,"base_url":base}, 3600
    if provider == "1secmail":
        import secrets, string
        local = name or "".join(secrets.choice(string.ascii_lowercase+string.digits) for _ in range(13))
        ds, _ = await request(session,"GET","https://www.1secmail.com/api/v1/",params={"action":"getDomainList"})
        ds = [x.strip().lower().lstrip("@") for x in ds if isinstance(x,str) and x.strip()]
        dom = secrets.choice(ds) if domain in ("","random") else domain
        if dom not in ds: raise ValueError("Домен 1secmail недоступен")
        return local+"@"+dom, {"login":local,"domain":dom}, 3600
    if provider=="nenzmail":
        data,_=await request(session,"POST","https://api.nenzmail.com/api/inbox/create")
        address=str(data.get("email") or data.get("address") or "").strip().lower()
        if not address or "@" not in address:
            raise RuntimeError("NenzMail не вернул корректный адрес")
        return address, {"address":address}, min(int(data.get("ttl") or 3600),3600)
    if provider == "guerrilla":
        import secrets, string
        params={"f":"get_email_address","ip":"127.0.0.1","agent":"TEMPMAIL Telegram","lang":"en"}
        data,headers=await request(session,"GET","https://api.guerrillamail.com/ajax.php",params=params)
        sid=str(data.get("sid_token") or "")
        if not sid:
            cookie=headers.get("Set-Cookie","")
            sid=cookie.split("PHPSESSID=",1)[1].split(";",1)[0] if "PHPSESSID=" in cookie else ""
        if not data.get("email_addr") or not sid:
            raise RuntimeError("Guerrilla Mail не выдал адрес или токен сессии")
        if name:
            changed,_=await request(session,"GET","https://api.guerrillamail.com/ajax.php",params={"f":"set_email_user","email_user":name,"lang":"en","ip":"127.0.0.1","agent":"TEMPMAIL Telegram","sid_token":sid},headers={"Cookie":"PHPSESSID="+sid})
            if changed.get("email_addr"): data=changed
        return data["email_addr"], {"sid":sid,"seq":0,"address":data["email_addr"]}, 3600
    raise ValueError("Неизвестный почтовый сервис")

async def messages(provider,address,meta,session):
    if provider in ("mailtm","mailgw"):
        base=meta.get("base_url","https://api.mail.gw" if provider=="mailgw" else "https://api.mail.tm")
        data,_=await request(session,"GET",base+"/messages",headers={"Authorization":"Bearer "+meta["token"]})
        return [{"id":str(m["id"]),"subject":m.get("subject") or "(без темы)","from":sender_address(m.get("from")),"intro":m.get("intro",""),"created":m.get("createdAt","")} for m in members(data)]
    if provider=="1secmail":
        data,_=await request(session,"GET","https://www.1secmail.com/api/v1/",params={"action":"getMessages","login":meta["login"],"domain":meta["domain"]})
        return [{"id":str(m["id"]),"subject":m.get("subject") or "(без темы)","from":m.get("from","?"),"intro":m.get("subject",""),"created":m.get("date","")} for m in data]
    if provider=="nenzmail":
        url="https://api.nenzmail.com/api/inbox/"+quote(address,safe="")+"/emails"
        data,_=await request(session,"GET",url)
        items=data if isinstance(data,list) else data.get("emails") or data.get("messages") or data.get("data") or []
        return [{"id":str(x.get("id")),"subject":x.get("subject") or "(без темы)","from":x.get("from") or x.get("sender") or "?","intro":x.get("text") or x.get("preview") or x.get("snippet") or x.get("subject") or "","created":x.get("date") or x.get("createdAt") or ""} for x in items if isinstance(x,dict) and x.get("id") is not None]
    if provider=="guerrilla":
        data,_=await request(session,"GET","https://api.guerrillamail.com/ajax.php",params={"f":"check_email","seq":meta.get("seq",0),"ip":"127.0.0.1","agent":"TEMPMAIL Telegram","sid_token":meta["sid"]},headers={"Cookie":"PHPSESSID="+meta["sid"]})
        items=data.get("list",[])
        if items: meta["seq"]=max(meta.get("seq",0),max(int(x.get("mail_id",0)) for x in items))
        return [{"id":str(m.get("mail_id")),"subject":m.get("mail_subject") or "(без темы)","from":m.get("mail_from","?"),"intro":m.get("mail_excerpt",""),"created":m.get("mail_timestamp","")} for m in items]
    return []

async def read(provider,address,meta,message_id,session):
    if provider=="nenzmail":
        m,_=await request(session,"GET","https://api.nenzmail.com/api/email/"+quote(str(message_id),safe=""))
        body=m.get("text") or html_to_text(m.get("html") or m.get("body")) or "Нет текстовой версии письма."
        return {"id":str(m.get("id") or message_id),"subject":m.get("subject") or "(без темы)","from":m.get("from") or m.get("sender") or "?","created":m.get("date") or m.get("createdAt") or "","text":body}
    if provider in ("mailtm","mailgw"):
        base=meta.get("base_url","https://api.mail.gw" if provider=="mailgw" else "https://api.mail.tm")
        m,_=await request(session,"GET",base+f"/messages/{quote(str(message_id),safe='')}",headers={"Authorization":"Bearer "+meta["token"]})
        return {"id":str(m["id"]),"subject":m.get("subject") or "(без темы)","from":sender_address(m.get("from")),"created":m.get("createdAt",""),"text":m.get("text") or html_to_text(m.get("html")) or m.get("intro") or "Нет текстовой версии письма."}
    if provider=="1secmail":
        m,_=await request(session,"GET","https://www.1secmail.com/api/v1/",params={"action":"readMessage","login":meta["login"],"domain":meta["domain"],"id":message_id})
        return {"id":str(m["id"]),"subject":m.get("subject") or "(без темы)","from":m.get("from","?"),"created":m.get("date",""),"text":m.get("textBody") or html_to_text(m.get("htmlBody") or m.get("body")) or "Нет текстовой версии письма."}
    if provider=="guerrilla":
        m,_=await request(session,"GET","https://api.guerrillamail.com/ajax.php",params={"f":"fetch_email","email_id":message_id,"ip":"127.0.0.1","agent":"TEMPMAIL Telegram","sid_token":meta["sid"]},headers={"Cookie":"PHPSESSID="+meta["sid"]})
        return {"id":str(message_id),"subject":m.get("mail_subject") or "(без темы)","from":m.get("mail_from","?"),"created":m.get("mail_timestamp",""),"text":html_to_text(m.get("mail_body")) or m.get("mail_excerpt","")}
    raise ValueError("Неизвестный сервис")

async def delete(provider, meta, session):
    if provider in ("mailtm","mailgw"):
        base=meta.get("base_url","https://api.mail.gw" if provider=="mailgw" else "https://api.mail.tm")
        await request(session,"DELETE",base+f"/accounts/{quote(str(meta['api_id']),safe='')}",headers={"Authorization":"Bearer "+meta["token"]})
    elif provider=="nenzmail":
        await request(session,"DELETE","https://api.nenzmail.com/api/inbox/"+quote(str(meta.get("address","")),safe=""))
    elif provider=="guerrilla":
        await request(session,"GET","https://api.guerrillamail.com/ajax.php",params={"f":"forget_me","email_addr":meta.get("address",""),"ip":"127.0.0.1","agent":"TEMPMAIL Telegram","sid_token":meta["sid"]},headers={"Cookie":"PHPSESSID="+meta["sid"]})

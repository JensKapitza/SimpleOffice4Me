package de.simpleoffice4me.android;

import android.util.Base64;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.nio.charset.StandardCharsets;

/** Native adapter to the existing session- and descriptor-bound folder staging routes. */
final class AndroidFolderStageApi implements FolderStagedTransfer.Api {
    private final FolderStageHttp http;
    private final JSONObject descriptor;
    private final String descriptorHeader;
    private final String context;

    AndroidFolderStageApi(FolderStageHttp http, String importId, AndroidFolderImportInventory.Entry entry)
            throws IOException {
        this.http=http;
        if(importId==null||!importId.matches("[0-9a-f]{32}"))throw new IOException("Invalid folder import reference");
        try {
            descriptor=new JSONObject().put("client_import_id",importId)
                    .put("relative_path",entry.relativePath).put("filename",entry.fileName())
                    .put("source_identity",entry.sourceIdentity)
                    .put("source_modified_ms",entry.sourceModifiedMs==null?JSONObject.NULL:entry.sourceModifiedMs);
        }catch(JSONException error){throw invalid();}
        byte[] raw=descriptor.toString().getBytes(StandardCharsets.UTF_8);
        descriptorHeader=Base64.encodeToString(raw,Base64.URL_SAFE|Base64.NO_WRAP);
        if(descriptorHeader.length()>8192)throw new IOException("Folder descriptor exceeds server limit");
        var sha=FolderStagedTransfer.digest();sha.update(raw);context=FolderStagedTransfer.hex(sha.digest());
    }

    String context(){return context;}
    @Override public FolderStagedTransfer.Status initialize(long total,String sha256)throws IOException {
        try {
            var body=new JSONObject().put("purpose","folder-file").put("total_bytes",total)
                    .put("sha256",sha256).put("descriptor",descriptor).put("preview_tags","").put("preview_state","");
            return parseStatus(http.initialize(body.toString().getBytes(StandardCharsets.UTF_8)));
        }catch(JSONException error){throw invalid();}
    }
    @Override public FolderStagedTransfer.Status status(String token)throws IOException {
        return parseStatus(http.status(token,descriptorHeader));
    }
    @Override public FolderStagedTransfer.Status put(String token,long offset,byte[] body,int length,String sha256)throws IOException {
        return parseStatus(http.put(token,descriptorHeader,offset,body,length,sha256));
    }
    @Override public FolderStagedTransfer.Receipt finish(String token)throws IOException {
        try{
            JSONObject object=new JSONObject(http.finish(token,descriptorHeader));
            if(object.length()!=2||!(object.get("replayed") instanceof Boolean))throw invalid();
            return new FolderStagedTransfer.Receipt(string(object,"document_id"),(Boolean)object.get("replayed"));
        }catch(JSONException error){throw invalid();}
    }
    void delete(String token)throws IOException{http.delete(token,descriptorHeader);}
    private static FolderStagedTransfer.Status parseStatus(String json)throws IOException{
        try{
            JSONObject object=new JSONObject(json);
            String state=string(object,"state");
            boolean receipt="committed".equals(state)||"confirmation_required".equals(state);
            int expected=receipt?4:5;
            if(object.has("retained_metadata")){
                if(receipt||!(object.get("retained_metadata") instanceof Boolean))throw invalid();
                expected++;
            }
            if(object.length()!=expected)throw invalid();
            long chunk=receipt?0:integer(object,"chunk_bytes");
            if(chunk<0||chunk>Integer.MAX_VALUE)throw invalid();
            return new FolderStagedTransfer.Status(string(object,"upload_id"),integer(object,"total_bytes"),
                    integer(object,"offset"),(int)chunk,state);
        }catch(JSONException error){throw invalid();}
    }
    private static String string(JSONObject object,String key)throws JSONException,IOException{
        Object value=object.get(key);if(!(value instanceof String))throw invalid();return (String)value;
    }
    private static long integer(JSONObject object,String key)throws JSONException,IOException{
        Object value=object.get(key);
        if(!(value instanceof Integer)&&!(value instanceof Long))throw invalid();
        return ((Number)value).longValue();
    }
    private static IOException invalid(){return new IOException("Invalid staged folder response");}
}

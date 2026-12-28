package de.simpleoffice4me.android;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/** Metadata-only durable cursor for a single verified folder import. */
final class FolderStageCursor {
    record Value(String snapshot, int completed, long bytes, FolderStagedTransfer.Checkpoint active) {}
    private FolderStageCursor() {}
    static String encode(Value value) throws IOException {
        validate(value);
        String result=value.snapshot()+"|"+value.completed()+"|"+value.bytes();
        var active=value.active();
        if(active!=null)result+="|"+active.token()+"|"+active.total()+"|"+active.sha256()+"|"+active.context()+"|"+active.chunkBytes()+"|"+active.offset();
        return result;
    }
    static Value decode(String encoded) throws IOException {
        if(encoded==null||encoded.length()>512)throw invalid();
        String[] parts=encoded.split("\\|",-1);
        if(parts.length!=3&&parts.length!=9)throw invalid();
        try {
            var active=parts.length==9?new FolderStagedTransfer.Checkpoint(parts[3],number(parts[4]),
                parts[5],parts[6],Math.toIntExact(number(parts[7])),number(parts[8])):null;
            Value value=new Value(parts[0],Math.toIntExact(number(parts[1])),number(parts[2]),active);
            validate(value);return value;
        }catch(IllegalArgumentException|ArithmeticException e){throw invalid();}
    }
    static void validate(Value value)throws IOException {
        if(value==null||!hex(value.snapshot(),64)||value.completed()<0||value.bytes()<0)throw invalid();
        var a=value.active();
        if(a!=null&&(!hex(a.token(),32)||!hex(a.sha256(),64)||!hex(a.context(),64)
                ||a.total()<=0||a.total()>FolderStagedTransfer.MAX_TOTAL||a.chunkBytes()<1||a.chunkBytes()>FolderStagedTransfer.MAX_CHUNK
                ||a.offset()<0||a.offset()>a.total()||a.offset()!=a.total()&&a.offset()%a.chunkBytes()!=0))throw invalid();
    }
    static Value checkpoint(Value before,FolderStagedTransfer.Checkpoint next)throws IOException {
        validate(before);
        if(next==null)throw invalid();
        var value=new Value(before.snapshot(),before.completed(),before.bytes(),next);validate(value);
        var old=before.active();
        if(old!=null&&(!old.token().equals(next.token())||!old.context().equals(next.context())||!old.sha256().equals(next.sha256())
                ||old.total()!=next.total()||old.chunkBytes()!=next.chunkBytes()||old.offset()>next.offset()))throw invalid();
        return value;
    }
    static Value advance(Value before,int count,long bytes,boolean stagedReceipt)throws IOException {
        validate(before);
        if(count<=0||bytes<0||before.active()!=null&&(!stagedReceipt||count!=1||bytes!=before.active().total()||before.active().offset()!=bytes)
                ||before.active()==null&&stagedReceipt)throw invalid();
        try {return new Value(before.snapshot(),Math.addExact(before.completed(),count),Math.addExact(before.bytes(),bytes),null);}
        catch(ArithmeticException e){throw invalid();}
    }
    static Value requireSnapshot(Value saved,String actual,int count,long bytes)throws IOException {
        validate(saved);
        if(!saved.snapshot().equals(actual)||saved.completed()!=count||saved.bytes()!=bytes)throw new FolderStagedTransfer.SourceChanged();
        return saved;
    }
    static void field(MessageDigest digest,String value){
        byte[] bytes=value.getBytes(StandardCharsets.UTF_8);int n=bytes.length;
        digest.update((byte)(n>>>24));digest.update((byte)(n>>>16));digest.update((byte)(n>>>8));digest.update((byte)n);digest.update(bytes);
    }
    private static long number(String value){if(!value.matches("0|[1-9][0-9]{0,18}"))throw new NumberFormatException();return Long.parseLong(value);}
    private static boolean hex(String value,int n){return value!=null&&value.length()==n&&value.matches("[0-9a-f]+");}
    private static IOException invalid(){return new IOException("Folder checkpoint does not match verified selection");}
}

package de.simpleoffice4me.android;

import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

final class FolderStagedTransfer {
    static final int BUFFER_BYTES = 64 * 1024;
    static final int MAX_CHUNK = 8 * 1024 * 1024;
    static final long MAX_TOTAL = (1L << 53) - 1;
    static final long UNAVAILABLE = -1;
    static final class SourceChanged extends IOException {
        SourceChanged() { super("Staged source changed"); }
    }
    interface Source { InputStream open() throws IOException; void verifySnapshot() throws IOException; }
    interface Api {
        Status initialize(long total, String sha256) throws IOException;
        Status status(String token) throws IOException;
        Status put(String token, long offset, byte[] body, int length, String sha256) throws IOException;
        Receipt finish(String token) throws IOException;
    }
    interface Store { Checkpoint load() throws IOException; void save(Checkpoint checkpoint) throws IOException; }
    interface Observer { void check() throws IOException; void confirmed(long offset, long total); void beforeFinalize() throws IOException; }
    record Status(String token, long total, long offset, int chunkBytes, String state) {}
    record Checkpoint(String token, long total, String sha256, String context, int chunkBytes, long offset) {}
    record Receipt(String documentId, boolean replayed) {}

    private FolderStagedTransfer() {}

    static boolean validLimit(long limit) { return limit >= UNAVAILABLE && limit <= MAX_TOTAL; }
    static boolean allowedSize(long limit, long size) {
        return validLimit(limit) && limit != UNAVAILABLE && size > 0 && size <= MAX_TOTAL
                && (limit == 0 || size <= limit);
    }

    static Receipt transfer(Source source, Api api, Store store, Observer observer, long total,
            String context) throws IOException {
        if (total <= 0 || total > MAX_TOTAL || !isDigest(context)) throw new IOException("Invalid staged source");
        source.verifySnapshot();
        String expected = hashSource(source, total, observer);
        source.verifySnapshot();
        observer.check();
        Checkpoint saved = store.load();
        Status status;
        int chunk;
        if (saved == null) {
            status = api.initialize(total, expected);
            validate(status, null, total, 0, 0, false);
            if (status.offset() != 0) throw new IOException("Invalid initial offset");
            chunk = status.chunkBytes();
        } else {
            if (!isToken(saved.token()) || saved.chunkBytes() < 1 || saved.chunkBytes() > MAX_CHUNK
                    || saved.offset() < 0 || saved.offset() > saved.total()
                    || (saved.offset() != saved.total() && saved.offset() % saved.chunkBytes() != 0)) {
                throw new IOException("Invalid saved staged status");
            }
            if (saved.total() != total || !expected.equals(saved.sha256()) || !context.equals(saved.context()))
                throw new SourceChanged();
            status = api.status(saved.token());
            validate(status, saved.token(), total, saved.offset(), saved.chunkBytes(), true);
            chunk = saved.chunkBytes();
        }
        long offset = status.offset();
        String token = status.token();
        store.save(new Checkpoint(token,total,expected,context,chunk,offset));
        observer.confirmed(offset,total);
        if (offset < total) {
            MessageDigest whole = digest();
            byte[] buffer = new byte[chunk];
            try (InputStream input = source.open()) {
                if (input == null) throw new IOException("Unreadable staged source");
                // Reopen the SAF stream and read/discard prefix with bounded memory; no seek assumption.
                long consumed = 0;
                while (consumed < offset) {
                    int count = (int)Math.min(buffer.length, offset-consumed);
                    readExactly(input,buffer,count,observer);
                    whole.update(buffer,0,count);
                    consumed += count;
                }
                while (offset < total) {
                    int count=(int)Math.min(chunk,total-offset);
                    readExactly(input,buffer,count,observer);
                    whole.update(buffer,0,count);
                    MessageDigest part=digest();
                    part.update(buffer,0,count);
                    observer.check();
                    Status next=api.put(token,offset,buffer,count,hex(part.digest()));
                    validate(next,token,total,offset,chunk,false);
                    if (next.offset()!=offset+count) throw new IOException("Invalid acknowledgement");
                    offset=next.offset();
                    store.save(new Checkpoint(token,total,expected,context,chunk,offset));
                    observer.confirmed(offset,total);
                }
                observer.check();
                if (input.read()!=-1 || !expected.equals(hex(whole.digest()))) {
                    throw new SourceChanged();
                }
            }
        }
        source.verifySnapshot();
        observer.check();
        observer.beforeFinalize();
        Receipt receipt=api.finish(token);
        if (receipt==null || receipt.documentId()==null || !receipt.documentId().matches("[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")) {
            throw new IOException("Unconfirmed import receipt");
        }
        // Caller atomically advances folder cursor and removes this checkpoint after receipt.
        return receipt;
    }

    private static void validate(Status value,String token,long total,long minimum,int chunk,boolean resume)throws IOException {
        if (value==null || !isToken(value.token()) || token!=null&&!token.equals(value.token())
                || value.total()!=total || value.offset()<minimum || value.offset()>total) {
            throw new IOException("Invalid staged status");
        }
        if (resume && value.offset()==total && ("committed".equals(value.state()) || "confirmation_required".equals(value.state()))) return;
        if (value.chunkBytes()<1 || value.chunkBytes()>MAX_CHUNK || chunk!=0&&value.chunkBytes()!=chunk
                || value.offset()!=total&&value.offset()%value.chunkBytes()!=0
                || !(value.offset()==total?"ready":"open").equals(value.state())) throw new IOException("Invalid staged status");
    }
    private static String hashSource(Source source,long total,Observer observer)throws IOException {
        MessageDigest sha=digest();byte[] buffer=new byte[BUFFER_BYTES];long remaining=total;
        try (InputStream input=source.open()) {
            if (input==null) throw new IOException("Unreadable staged source");
            while (remaining>0) {
                int count=(int)Math.min(remaining,buffer.length);
                readExactly(input,buffer,count,observer);sha.update(buffer,0,count);remaining-=count;
            }
            observer.check();if(input.read()!=-1)throw new SourceChanged();
        }
        return hex(sha.digest());
    }
    private static void readExactly(InputStream input,byte[] target,int length,Observer observer)throws IOException {
        int count=0;
        while(count<length){observer.check();int read=input.read(target,count,Math.min(BUFFER_BYTES,length-count));
            if(read<0)throw new SourceChanged();if(read==0)throw new IOException("Staged source unreadable");count+=read;}
    }
    static MessageDigest digest() {try{return MessageDigest.getInstance("SHA-256");}catch(NoSuchAlgorithmException e){throw new IllegalStateException("SHA-256 unavailable");}}
    static String hex(byte[] value){StringBuilder result=new StringBuilder(value.length*2);for(byte b:value){result.append(Character.forDigit((b&255)>>>4,16));result.append(Character.forDigit(b&15,16));}return result.toString();}
    private static boolean isToken(String value){return value!=null&&value.matches("[0-9a-f]{32}");}
    private static boolean isDigest(String value){return value!=null&&value.matches("[0-9a-f]{64}");}
}

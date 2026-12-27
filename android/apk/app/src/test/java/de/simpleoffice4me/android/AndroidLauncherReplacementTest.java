package de.simpleoffice4me.android;

import org.junit.Test;

public class AndroidLauncherReplacementTest {
    private static void check(boolean value, String test) {
        if (!value) throw new AssertionError(test);
    }

    @Test
    public void freshLaunchAndSameSessionRecreationRequireExactIdentity() {
        var m=new AndroidLauncherReplacement();
        var old=new Object();var other=new Object();
        var a=m.begin(old,"old",0,20);
        check(a!=null&&m.begin(other,"old",1,20)==null,"one launcher");
        check(m.preflight(a,old,true,2)==AndroidLauncherReplacement.Decision.WAIT,"old Activity active");
        check(m.preflight(a,null,false,3)==AndroidLauncherReplacement.Decision.WAIT,"old resources pending");
        check(m.preflight(a,null,true,4)==AndroidLauncherReplacement.Decision.READY,"fresh auth permitted only after teardown");
        check(m.claimLaunch(a,other,true).isEmpty()&&m.claimLaunch(a,null,false).isEmpty(),"unexpected view or resources blocks launch");
        String ticket=m.claimLaunch(a,null,true);
        check(!ticket.isEmpty()&&m.expectedLaunch(ticket)&&m.claimLaunch(a,null,true).isEmpty(),"one launch claim");
        check(m.begin(null,"",5,20)==null&&!m.completeLaunch("wrong","new"),"no concurrent startup until exact Activity acceptance");
        check(m.completeLaunch(ticket,"new")&&!m.expectedLaunch(ticket),"exact ticket consumed");
        check(m.allowsOrdinaryNavigation("new")&&m.allowsRecreation(ticket,"new")&&!m.allowsRecreation(ticket,"old"),"same-session recreation only");
        var b=m.begin(old,"new",10,20);
        check(m.preflight(b,other,true,11)==AndroidLauncherReplacement.Decision.FAILED,"rotation/new Activity blocks stale attempt");
        check(!m.allowsOrdinaryNavigation("new"),"retired generation denied even after failed replacement");
        var c=m.begin(null,"",20,20);
        check(m.preflight(c,null,false,39)==AndroidLauncherReplacement.Decision.WAIT,"bounded pending");
        check(m.preflight(c,null,true,40)==AndroidLauncherReplacement.Decision.FAILED,"timeout before auth");
        var d=m.begin(null,"",41,20);
        check(m.preflight(d,null,true,42)==AndroidLauncherReplacement.Decision.READY,"cold start");
        m.abort(c);
        check(!m.claimLaunch(d,null,true).isEmpty(),"stale abort no effect");
        m.abort(d);
        check(m.begin(null,"",43,20)!=null,"explicit retry allowed, actual registry still checked");
    }
}

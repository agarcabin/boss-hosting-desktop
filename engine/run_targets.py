"""Per-task goals. Zero in the non-null max_views column means no view limit."""


def resolve(target=None,max_views=None):
    greetings=150 if target is None else target
    views=0 if max_views is None else max_views
    if type(greetings) is not int or greetings<1 or type(views) is not int or views<0:
        raise ValueError('target must be positive and max_views non-negative')
    return greetings,views
